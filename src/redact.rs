//! Remove matched bytes as soon as the policy can settle their positions.
mod columns;
pub(crate) use columns::{Columns, MAX_WIDTH as MAX_COLUMN_WIDTH};
mod fixed;
mod screen;
#[cfg(all(
    target_arch = "aarch64",
    target_feature = "neon",
    target_endian = "little"
))]
mod short;
use super::{Matcher, Policy, checksum};
pub(crate) use fixed::Fixed;
use std::io::{self, Write};

// If all patterns require one of a few bytes at the same offset, their
// absence rules out all starts up through that position. Inspect parsed
// literals only, never the syntax of escapes, flags or alternatives.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) struct Probe {
    offset: usize,
    bytes: [u8; 4],
    len: u8,
}

impl Probe {
    pub(crate) fn merge(mut self, next: Self) -> Option<Self> {
        if self.offset != next.offset {
            return None;
        }
        let byte = next.bytes[0];
        let len = self.len as usize;
        if !self.bytes[..len].contains(&byte) {
            *self.bytes.get_mut(len)? = byte;
            self.len += 1;
        }
        Some(self)
    }

    #[inline]
    fn absent(&self, data: &[u8]) -> bool {
        let [a, b, c, d] = self.bytes;
        match self.len {
            #[cfg(all(target_arch = "aarch64", target_feature = "neon"))]
            1 if data.len() >= 512 => !screen::contains(a, data),
            1 => memchr::memchr(a, data).is_none(),
            2 => memchr::memchr2(a, b, data).is_none(),
            3 => memchr::memchr3(a, b, c, data).is_none(),
            _ => memchr::memchr2(a, b, data).is_none() && memchr::memchr2(c, d, data).is_none(),
        }
    }

    pub(crate) fn from_hir(hir: &regex_syntax::hir::Hir) -> Option<Self> {
        use regex_syntax::hir::HirKind;
        let parts = match hir.kind() {
            HirKind::Concat(parts) => parts.as_slice(),
            _ => std::slice::from_ref(hir),
        };
        let mut offset = 0;
        let mut fallback = None;
        for part in parts {
            if let HirKind::Literal(lit) = part.kind() {
                for (i, &byte) in lit.0.iter().enumerate() {
                    let probe = Self {
                        offset: offset + i,
                        bytes: [byte; 4],
                        len: 1,
                    };
                    if byte.is_ascii_punctuation() {
                        return Some(probe);
                    }
                    fallback.get_or_insert(probe);
                }
            }
            let props = part.properties();
            if props.minimum_len() != props.maximum_len() {
                break;
            }
            offset += props.minimum_len()?;
        }
        fallback
    }
}

/// Incremental deletion for a single decoded byte field.
///
/// All matches refer to the original bytes. For each rule and start offset the
/// regex's normal alternatives and greediness select one range. Delete the
/// union, including overlapping ranges. The output is never scanned again.
/// This byte API does not parse JSON, preserve Unicode scalars or undo writes.
/// Use [Policy::scan] with a separate hold buffer for all-or-nothing denial.
pub struct Redactor<'a> {
    policy: &'a Policy,
    buffer: Vec<u8>,
    // One original byte before the first undecided position, for ASCII boundaries.
    context: usize,
    // A previous match can cover the beginning of the undecided suffix.
    covered: usize,
    failed: bool,
}

// Enough for six 64-byte blocks. Never retain a whole block for batching.
const JOIN: usize = 384;

impl Policy {
    /// Start a deletion stream. Reuse the compiled policy across fields.
    ///
    /// ```
    /// use stream_dlp::Policy;
    /// let policy = Policy::compile(&["private"], &[])?;
    /// let mut output = Vec::new();
    /// let mut r = policy.redactor();
    /// r.push(b"first pri", &mut output)?;
    /// r.push(b"vate second", &mut output)?;
    /// r.finish(&mut output)?;
    /// assert_eq!(output, b"first  second");
    /// # Ok::<(), Box<dyn std::error::Error>>(())
    /// ```
    pub fn redactor(&self) -> Redactor<'_> {
        Redactor {
            policy: self,
            buffer: Vec::with_capacity((self.overlap + 1) + JOIN.max(self.overlap + 1)),
            context: 0,
            covered: 0,
            failed: false,
        }
    }

    // The regular scanner resolves ties by rule number. For deletion another
    // rule beginning at the same offset may cover more bytes. Restrict tie
    // checks to a single maximum match and one byte of following context.
    fn deletion_range(&self, data: &[u8], at: usize) -> Option<std::ops::Range<usize>> {
        let hit = self.matcher.find(data, at)?;
        let hit = match &self.checked {
            Some(checked) => checked.verify(data, hit)?,
            None => hit,
        };
        let mut end = hit.end;
        if end - hit.start < self.overlap {
            let rules = match (&self.checked, &self.matcher) {
                (Some(c), _) => &c.rules,
                (_, Matcher::Multiple(_, rules) | Matcher::Separate(rules)) => rules,
                (_, Matcher::Identifiers(_)) => return Some(hit.start..end),
            };
            let input = &data[..data.len().min(hit.start.saturating_add(self.overlap + 1))];
            for (i, re) in rules.iter().enumerate() {
                if i == hit.rule {
                    continue;
                }
                if let Some(m) = re.find_at(input, hit.start) {
                    if m.start() == hit.start
                        && m.end() > end
                        && (self.checked.as_ref().is_none_or(|c| c.mask & (1 << i) == 0)
                            || checksum::valid(m.as_bytes()))
                    {
                        end = m.end();
                    }
                }
            }
        }
        Some(hit.start..end)
    }

    // Resolve only match starts in [from, stop). No byte at or past stop
    // may be released, even if we found a match that crosses stop.
    #[inline(always)]
    fn emit<W: Write + ?Sized>(
        &self,
        data: &[u8],
        from: usize,
        stop: usize,
        covered: usize,
        out: &mut W,
    ) -> io::Result<usize> {
        if let Some(fixed) = &self.fixed {
            return fixed.emit(data, from, stop, covered, out);
        }
        if let Some(columns) = &self.columns {
            return columns.emit(data, from, stop, covered, out);
        }
        let mut cursor = from;
        let mut keep = from + covered;
        while cursor < stop {
            let Some(hit) = self.deletion_range(data, cursor) else {
                break;
            };
            if hit.start >= stop {
                break;
            }
            if keep < hit.start {
                out.write_all(&data[keep..hit.start])?;
            }
            keep = keep.max(hit.end);
            cursor = hit.start + 1;
        }
        if keep < stop {
            out.write_all(&data[keep..stop])?;
        }
        Ok(keep.saturating_sub(stop))
    }
}

impl Redactor<'_> {
    /// Bytes held between calls, including up to one left-context byte.
    pub fn retained_bytes(&self) -> usize {
        self.buffer.len()
    }

    /// Feed a fragment and write settled bytes to the same sink on every call.
    /// A failed or interrupted write sequence permanently invalidates this stream.
    pub fn push<W: Write + ?Sized>(&mut self, data: &[u8], out: &mut W) -> io::Result<()> {
        if self.failed {
            return Err(io::Error::other("redaction stream failed"));
        }
        if data.is_empty() {
            return Ok(());
        }
        self.failed = true;
        // When the pending suffix is no longer than the probe offset,
        // a possible match must have its trigger in the new fragment.
        if let Some(probe) = self.policy.probe {
            let n = probe.offset;
            let pending = self.buffer.len() - self.context;
            #[cfg(all(
                target_arch = "aarch64",
                target_feature = "neon",
                target_endian = "little"
            ))]
            if data.len() <= JOIN
                && data.len() % 64 == 0
                && (pending == n || pending == self.policy.overlap)
                && (self.policy.fixed.is_some() || self.policy.columns.is_some())
                && self.short(probe, data, out)?
            {
                self.failed = false;
                return Ok(());
            }
            if self.covered == 0
                && pending <= n
                && match &self.policy.fixed {
                    Some(f) => f.absent(probe, &self.buffer[self.context..], data),
                    _ => probe.absent(data),
                }
            {
                self.clean(n, data, out)?;
                self.failed = false;
                return Ok(());
            }
        }
        let width = self.policy.overlap;
        let mut from = 0;
        if !self.buffer.is_empty() {
            // Resolve small chunks in one scan. For a large chunk, join only
            // enough bytes to settle the old tail and one new start.
            let head = if data.len() <= JOIN.max(width + 1) {
                data.len()
            } else {
                width + 1
            };
            self.buffer.extend_from_slice(&data[..head]);
            let stop = self.buffer.len().saturating_sub(width);
            if stop > self.context {
                self.covered =
                    self.policy
                        .emit(&self.buffer, self.context, stop, self.covered, out)?;
                if head == data.len() {
                    self.buffer.copy_within(stop - 1.., 0);
                    self.buffer.truncate(width + 1);
                    self.context = 1;
                    self.trim(out)?;
                }
            }
            if head == data.len() {
                self.failed = false;
                return Ok(());
            }
            from = 1;
            self.buffer.clear();
        }
        let stop = data.len().saturating_sub(width);
        if stop > from {
            self.covered = self.policy.emit(data, from, stop, self.covered, out)?;
        }
        self.context = usize::from(stop > 0);
        self.buffer.extend_from_slice(&data[stop - self.context..]);
        self.trim(out)?;
        self.failed = false;
        Ok(())
    }

    #[inline]
    fn clean<W: Write + ?Sized>(&mut self, n: usize, data: &[u8], out: &mut W) -> io::Result<()> {
        let pending = self.buffer.len() - self.context;
        if data.len() > n {
            if pending != 0 {
                out.write_all(&self.buffer[self.context..])?;
            }
            let stop = data.len() - n;
            out.write_all(&data[..stop])?;
            self.buffer.clear();
            self.buffer.extend_from_slice(&data[stop - 1..]);
            self.context = 1;
        } else {
            // A tiny read may only settle bytes in the previous suffix.
            if pending + data.len() > n {
                let stop = self.buffer.len() + data.len() - n;
                out.write_all(&self.buffer[self.context..stop])?;
                self.buffer.drain(..stop - 1);
                self.context = 1;
            }
            self.buffer.extend_from_slice(data);
        }
        Ok(())
    }

    fn trim<W: Write + ?Sized>(&mut self, out: &mut W) -> io::Result<()> {
        // A single hit must not force every later clean chunk down the
        // general path. Settle the tail if it contains no possible probe.
        if let Some(probe) = self.policy.probe {
            let n = probe.offset;
            if self.buffer.len() > self.context + n
                && probe.absent(&self.buffer[self.context + n..])
            {
                let end = self.buffer.len() - n;
                let keep = self.context + self.covered;
                if keep < end {
                    out.write_all(&self.buffer[keep..end])?;
                }
                self.covered = keep.saturating_sub(end);
                self.context = 1;
                self.buffer.drain(..end - 1);
            }
        }
        Ok(())
    }
    /// Settle the final word boundary and emit the remaining clean bytes.
    /// This consumes the stream and does not flush or close the caller's sink.
    pub fn finish<W: Write + ?Sized>(self, out: &mut W) -> io::Result<()> {
        if self.failed {
            return Err(io::Error::other("redaction stream failed"));
        }
        self.policy.emit(
            &self.buffer,
            self.context,
            self.buffer.len(),
            self.covered,
            out,
        )?;
        Ok(())
    }
}
