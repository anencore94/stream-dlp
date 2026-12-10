//! Local, fixed-width source-code fingerprints for agent tool results.

use crate::{Hit, PolicyError};
use std::collections::hash_map::RandomState;
use std::hash::BuildHasher;
use std::mem::size_of_val;
use std::sync::Arc;

const MAX_CORPUS: usize = 1024 * 1024;
const EMPTY: u16 = u16::MAX;

fn whitespace(byte: u8) -> bool {
    matches!(byte, b' ' | b'\t'..=b'\r')
}

// The corpus holds at most 32,768 sources and 1 MiB of raw bytes, so a
// source number and a within-source offset fit in 16 and 32 bits respectively.
#[derive(Clone, Copy)]
struct Slot {
    source: u16,
    tag: u16,
    start: u32,
}

/// In-memory index of protected source excerpts.
///
/// Each source contributes every contiguous window of `width` bytes after
/// removing ASCII whitespace (space, tab, LF, vertical tab, form feed, CR).
/// The same normalization applies inside comments and quoted strings. Matching
/// is case-sensitive and byte-based. It preserves identifiers and punctuation.
/// The index keeps normalized source bytes locally for exact verification.
pub struct CodeIndex {
    sources: Box<[Box<[u8]>]>,
    slots: Box<[Slot]>,
    width: usize,
    base: u64,
    outgoing: u64,
    required: [Option<u8>; 8],
    pairs: [u64; 256],
}

impl CodeIndex {
    /// Index one or more sources in declaration order.
    ///
    /// The combined raw corpus may contain up to 1 MiB. Each source must
    /// supply at least `width` non-whitespace bytes, with `width` in 32..=1024.
    /// A window cannot span two sources. The lookup table uses at most 16 MiB.
    pub fn compile(sources: &[&[u8]], width: usize) -> Result<Self, PolicyError> {
        if !(32..=1024).contains(&width) {
            return Err(PolicyError("code width must be between 32 and 1024 bytes"));
        }
        if sources.is_empty() {
            return Err(PolicyError("expected at least one protected source"));
        }
        let mut remaining = MAX_CORPUS;
        let mut normalized = Vec::new();
        let mut windows = 0;
        for source in sources {
            remaining = remaining
                .checked_sub(source.len())
                .ok_or(PolicyError("protected sources exceed 1 MiB"))?;
            let bytes: Box<[u8]> = source.iter().copied().filter(|&b| !whitespace(b)).collect();
            if bytes.len() < width {
                return Err(PolicyError(
                    "normalized source is shorter than the code width",
                ));
            }
            windows += bytes.len() - width + 1;
            normalized.push(bytes);
        }

        // A randomized odd multiplier distributes the rolling fingerprints.
        // The table stays at most half full, including for highly repetitive code.
        let base = RandomState::new().hash_one(0u64) | 1;
        let empty = Slot {
            source: EMPTY,
            tag: 0,
            start: 0,
        };
        let required = required_bytes(&normalized, width);
        // An absent adjacent pair is an exact barrier. Collisions can
        // only make the scan fall back to full byte verification.
        let mut pairs = [0u64; 256];
        for bytes in &normalized {
            for pair in bytes.windows(2) {
                pairs[pair[0] as usize] |= 1 << (pair[1] & 63);
            }
        }
        let mut index = Self {
            pairs,
            required,
            sources: normalized.into_boxed_slice(),
            slots: vec![empty; (windows * 2).next_power_of_two()].into_boxed_slice(),
            width,
            base,
            outgoing: base.wrapping_pow(width as u32),
        };
        for (source, bytes) in index.sources.iter().enumerate() {
            let mut hash = 0;
            for (i, &byte) in bytes.iter().enumerate() {
                let old = if i < width { 0 } else { bytes[i - width] };
                hash = index.roll(hash, old, byte);
                if i + 1 >= width {
                    let start = i + 1 - width;
                    let slot = index.locate(hash, &bytes[start..=i], &[]);
                    // Keep only the lowest source id for an identical window.
                    if index.slots[slot].source == EMPTY {
                        index.slots[slot] = Slot {
                            source: source as u16,
                            tag: hash as u16,
                            start: start as u32,
                        };
                    }
                }
            }
        }
        Ok(index)
    }

    /// Heap bytes occupied by the table, normalized sources and their slice
    /// descriptors. Excludes allocator overhead, compilation scratch and scans.
    pub fn index_bytes(&self) -> usize {
        size_of_val(&*self.slots)
            + size_of_val(&*self.sources)
            + self.sources.iter().map(|s| s.len()).sum::<usize>()
    }

    /// Start a new field with independent, zero-based byte offsets.
    pub fn scan(&self) -> CodeScan<'_> {
        CodeScan::new(Index::Borrowed(self))
    }

    /// Start a field scan that owns a shared reference to the index.
    pub fn scan_shared(self: &Arc<Self>) -> CodeScan<'static> {
        CodeScan::new(Index::Shared(Arc::clone(self)))
    }

    // Look for a chain of impossible adjacent pairs less than one
    // window apart. The cut is between the two non-whitespace bytes.
    // Every window crossing such a cut is impossible, and every interior
    // segment is too short even before whitespace removal. A failed probe
    // invalidates the shortcut, never the candidate.
    fn barriers(&self, bytes: &[u8]) -> Option<(usize, usize)> {
        let stride = self.width - 1;
        let mut last = 0;
        let mut first = 0;
        while bytes.len() - last > stride {
            let end = last + stride;
            let cut = (end - stride / 2..=end).rev().find(|&cut| {
                let (a, b) = (bytes[cut - 1], bytes[cut]);
                !whitespace(a) && !whitespace(b) && self.pairs[a as usize] & (1 << (b & 63)) == 0
            })?;
            if first == 0 {
                first = cut;
            }
            last = cut;
        }
        Some((first, bytes.len() - last))
    }

    fn roll(&self, hash: u64, old: u8, new: u8) -> u64 {
        hash.wrapping_mul(self.base)
            .wrapping_add(u64::from(new))
            .wrapping_sub(u64::from(old).wrapping_mul(self.outgoing))
    }

    // Probe until the first empty slot or an exact match. Compare the ring's
    // two slices in place so a candidate never needs a contiguous copy.
    fn locate(&self, hash: u64, first: &[u8], second: &[u8]) -> usize {
        let mask = self.slots.len() - 1;
        let mut pos = (hash >> 32) as usize & mask;
        loop {
            let slot = self.slots[pos];
            if slot.source == EMPTY {
                return pos;
            }
            if slot.tag == hash as u16 {
                let start = slot.start as usize;
                let source = &self.sources[usize::from(slot.source)];
                let candidate = &source[start..start + self.width];
                if candidate.split_at(first.len()) == (first, second) {
                    return pos;
                }
            }
            pos = (pos + 1) & mask;
        }
    }
}

// A byte is mandatory iff no source has a run of 'width' bytes without it.
// Prefer an infrequent delimiter or identifier byte. A miss proves that no
// complete excerpt can be contained in the block, even after removing spaces.
fn required_bytes(sources: &[Box<[u8]>], width: usize) -> [Option<u8>; 8] {
    let mut possible = [true; 256];
    let mut counts = [0usize; 256];
    for source in sources {
        let mut last = [0usize; 256];
        for (i, &b) in source.iter().enumerate() {
            let k = usize::from(b);
            possible[k] &= i - last[k] < width;
            last[k] = i + 1;
            counts[k] += 1;
        }
        for k in 0..256 {
            possible[k] &= source.len() - last[k] < width;
        }
        if !possible.contains(&true) {
            return [None; 8];
        }
    }
    let mut candidates: Vec<_> = (0..=u8::MAX).filter(|&b| possible[b as usize]).collect();
    candidates.sort_unstable_by_key(|&b| (b.is_ascii_alphanumeric(), counts[b as usize], b));
    std::array::from_fn(|i| candidates.get(i).copied())
}

enum Index<'a> {
    Borrowed(&'a CodeIndex),
    Shared(Arc<CodeIndex>),
}

impl AsRef<CodeIndex> for Index<'_> {
    fn as_ref(&self) -> &CodeIndex {
        match self {
            Self::Borrowed(index) => index,
            Self::Shared(index) => index,
        }
    }
}

/// Incremental excerpt check for one field. Stores one normalized window and
/// one original byte offset per window byte, even across long whitespace runs.
pub struct CodeScan<'a> {
    index: Index<'a>,
    window: Box<[u8]>,
    offsets: Box<[usize]>,
    next: usize,
    filled: usize,
    hash: u64,
    received: usize,
    hit: Option<Hit>,
}

impl<'a> CodeScan<'a> {
    fn new(index: Index<'a>) -> Self {
        let width = index.as_ref().width;
        Self {
            index,
            window: vec![0; width].into_boxed_slice(),
            offsets: vec![0; width].into_boxed_slice(),
            next: 0,
            filled: 0,
            hash: 0,
            received: 0,
            hit: None,
        }
    }

    /// Append bytes. A hit names the earliest matching excerpt and the lowest
    /// zero-based source id in `Hit::rule`. Its original byte range includes
    /// intervening whitespace and excludes leading and trailing whitespace.
    /// A hit is final, while `None` is provisional until [`Self::finish`].
    pub fn push(&mut self, bytes: &[u8]) -> Option<Hit> {
        if self.hit.is_some() {
            return self.hit;
        }
        let index = self.index.as_ref();
        // Whitespace can be arbitrarily long. Count normalized bytes on each
        // edge, never assume a raw byte overlap is enough. Bound the extra
        // work on whitespace-heavy input and fall back to the full scanner.
        let width = index.width;
        if bytes.len() < (width * 8).max(512) {
            return self.consume(bytes);
        }
        let edges = if index
            .required
            .iter()
            .flatten()
            .any(|&b| memchr::memchr(b, bytes).is_none())
        {
            let edge = bytes.len() / 3;
            let boundary = |slice: &[u8], rev: bool| {
                let mut n = 0;
                for i in 0..slice.len() {
                    let b = slice[if rev { slice.len() - 1 - i } else { i }];
                    n += usize::from(!whitespace(b));
                    if n == width {
                        return Some(i + 1);
                    }
                }
                None
            };
            let prefix = if self.filled == 0 {
                Some(0)
            } else {
                boundary(&bytes[..edge], false)
            };
            prefix.zip(boundary(&bytes[bytes.len() - edge..], true))
        } else {
            index.barriers(bytes)
        };
        if let Some((head, tail)) = edges {
            if head > 0 && self.consume(&bytes[..head]).is_some() {
                return self.hit;
            }
            self.received += bytes.len() - head - tail;
            self.window.fill(0);
            self.filled = 0;
            self.next = 0;
            self.hash = 0;
            return self.consume(&bytes[bytes.len() - tail..]);
        }
        self.consume(bytes)
    }

    fn consume(&mut self, bytes: &[u8]) -> Option<Hit> {
        let index = self.index.as_ref();
        for (i, &byte) in bytes.iter().enumerate() {
            if whitespace(byte) {
                continue;
            }
            self.hash = index.roll(self.hash, self.window[self.next], byte);
            self.window[self.next] = byte;
            self.offsets[self.next] = self.received + i;
            self.next += 1;
            if self.next == index.width {
                self.next = 0;
            }
            if self.filled < index.width - 1 {
                self.filled += 1;
                continue;
            }
            let (second, first) = self.window.split_at(self.next);
            let slot = index.locate(self.hash, first, second);
            let source = index.slots[slot].source;
            if source != EMPTY {
                self.hit = Some(Hit {
                    rule: usize::from(source),
                    start: self.offsets[self.next],
                    end: self.received + i + 1,
                });
                return self.hit;
            }
        }
        self.received += bytes.len();
        None
    }

    /// Close this field and return its first verified match, if any.
    pub fn finish(self) -> Option<Hit> {
        self.hit
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_candidate_with_the_same_bucket_and_tag_still_needs_exact_bytes() {
        let index = CodeIndex::compile(&[&[b'x'; 32]], 32).unwrap();
        let pos = index.slots.iter().position(|s| s.source != EMPTY).unwrap();
        let fingerprint = ((pos as u64) << 32) | u64::from(index.slots[pos].tag);
        assert_eq!(index.locate(fingerprint, &[b'x'; 21], &[b'x'; 11]), pos);
        let miss = index.locate(fingerprint, &[b'x'; 21], &[b'y'; 11]);
        assert_eq!(index.slots[miss].source, EMPTY);
    }
}
