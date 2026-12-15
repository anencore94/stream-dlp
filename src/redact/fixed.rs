//! Short, equal-width ASCII literals with an optional bounded decimal suffix.
//! A candidate must have the right delimiter or a compatible letter and
//! digit at known offsets. All other layouts use the regular matcher.
use super::Probe;
use std::io::{self, Write};

pub(crate) struct Fixed {
    offset: usize,
    byte: u8,
    filter: u8,
    check_letters: u64,
    head: Option<u8>,
    keys: Box<[u64]>,
    shift: u32,
    mask: u64,
    fold: u64,
    prefix: usize,
    min_digits: usize,
    max_digits: usize,
}

// A single final class of word characters disjoint from digits. This keeps
// decimal runs unambiguous even when their length varies. Delegate ranges
// and default ASCII case folding to the same parser as the regular matcher.
fn letters(class: &str) -> Option<u64> {
    use regex_syntax::hir::{Class, HirKind};
    if class.is_empty() {
        return Some(0);
    }
    let inner = class.strip_prefix('[')?.strip_suffix(']')?;
    if !inner.bytes().all(|b| word(b) || b == b'-') {
        return None;
    }
    let parsed = regex_syntax::ParserBuilder::new()
        .utf8(false)
        .unicode(false)
        .case_insensitive(true)
        .build()
        .parse(class)
        .ok()?;
    let HirKind::Class(Class::Bytes(set)) = parsed.kind() else {
        return None;
    };
    let mut mask = 0;
    for range in set.ranges() {
        for b in range.start()..=range.end() {
            if !b.is_ascii_alphabetic() && b != b'_' {
                return None;
            }
            mask |= 1 << (b - 64);
        }
    }
    (mask != 0).then_some(mask)
}

fn split(pattern: &str) -> Option<(&[u8], usize, usize, u64)> {
    let (s, low, high, check_letters) = if let Some(id) = pattern.strip_prefix(r"\b") {
        let (head, tail) = id.strip_suffix(r"\b")?.split_once("[0-9]{")?;
        let (count, suffix) = tail.split_once('}')?;
        if !word(*head.as_bytes().first()?) {
            return None;
        }
        let parse = |s: &str| {
            if !s.bytes().all(|b| b.is_ascii_digit()) {
                return None;
            }
            s.parse::<usize>().ok()
        };
        let (min, max) = count.split_once(',').unwrap_or((count, count));
        let (lo, hi) = (parse(min)?, parse(max)?);
        if lo == 0 || lo > hi || hi > 64 {
            return None;
        }
        (head, lo, hi, letters(suffix)?)
    } else {
        (pattern, 0, 0, 0)
    };
    if !(1..=8).contains(&s.len()) || !s.bytes().all(|b| word(b) || b"-:/#@!=,".contains(&b)) {
        return None;
    }
    Some((s.as_bytes(), low, high, check_letters))
}

fn word(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

fn pack(bytes: &[u8]) -> u64 {
    let mut little = [0; 8];
    little[..bytes.len()].copy_from_slice(bytes);
    u64::from_le_bytes(little)
}

impl Fixed {
    pub(crate) fn compile(rules: &[String], probe: Option<Probe>) -> Option<Box<Self>> {
        let probe = probe?;
        let (first, min_digits, max_digits, check_letters) = split(rules.first()?)?;
        let prefix = first.len();
        let multiple = probe.len != 1;
        if probe.offset >= prefix || (multiple && min_digits == 0) {
            return None;
        }
        let size = (rules.len() * 4).next_power_of_two();
        let mut table = Self {
            offset: probe.offset,
            byte: probe.bytes[0],
            filter: u8::MAX,
            check_letters,
            head: first[0]
                .is_ascii_alphabetic()
                .then_some(first[0].to_ascii_lowercase()),
            keys: vec![0; size].into_boxed_slice(),
            shift: 64 - size.trailing_zeros(),
            mask: u64::MAX >> (8 * (8 - prefix)),
            fold: 0,
            prefix,
            min_digits,
            max_digits,
        };
        let mut common = [u8::MAX; 8];
        for (index, rule) in rules.iter().enumerate() {
            let (bytes, min, max, suffix) = split(rule)?;
            if bytes.len() != prefix
                || (min, max) != (min_digits, max_digits)
                || suffix != check_letters
                || (!multiple && bytes[probe.offset] != probe.bytes[0])
            {
                return None;
            }
            if !bytes[0].eq_ignore_ascii_case(&first[0]) {
                table.head = None;
            }
            let mut fold = 0;
            for (i, b) in bytes.iter().enumerate() {
                if b.is_ascii_alphabetic() {
                    fold |= 0x20 << (8 * i);
                    common[i] &= !0x20;
                }
                common[i] &= !(b ^ first[i]);
            }
            if index != 0 && table.fold != fold {
                return None;
            }
            table.fold = fold;
            let key = pack(bytes) | fold;
            let slot = table.slot(key);
            table.keys[slot] = key;
        }
        if multiple {
            // Pick the most selective common column when delimiters vary.
            // Every bit that differs between patterns or cases is ignored.
            let (i, &bits) = common[..prefix]
                .iter()
                .enumerate()
                .max_by_key(|(_, bits)| bits.count_ones())?;
            table.offset = i;
            table.byte = first[i];
            table.filter = bits;
        }
        Some(Box::new(table))
    }

    // Multiplicative hashing with exact key comparisons. Zero cannot be
    // a compiled key. At most one quarter of the table is occupied.
    #[inline]
    fn slot(&self, key: u64) -> usize {
        let mut slot = (key.wrapping_mul(0x9e3779b97f4a7c15) >> self.shift) as usize;
        while self.keys[slot] != 0 && self.keys[slot] != key {
            slot = (slot + 1) & (self.keys.len() - 1);
        }
        slot
    }

    #[inline]
    fn match_end(&self, data: &[u8], start: usize) -> Option<usize> {
        // Formatting punctuation is frequent in logs. Reject a missing
        // decimal suffix before doing a dictionary lookup.
        if self.min_digits != 0 && !data[start + self.prefix + self.min_digits - 1].is_ascii_digit()
        {
            return None;
        }
        let tail = &data[start..];
        let raw = if let Some(head) = tail.first_chunk::<8>() {
            u64::from_le_bytes(*head) & self.mask
        } else {
            pack(&tail[..self.prefix])
        };
        // Only columns that are ASCII letters in every pattern are folded.
        let key = raw | self.fold;
        if key == 0 || self.keys[self.slot(key)] != key {
            return None;
        }
        let mut end = start + self.prefix;
        if self.max_digits == 0 {
            return Some(end);
        }
        if start > 0 && word(data[start - 1]) {
            return None;
        }
        // A shorter decimal run cannot end on a word boundary when another
        // digit follows. This is also true for a run longer than the limit.
        let required = end + self.min_digits;
        if !data[end..required].iter().all(u8::is_ascii_digit) {
            return None;
        }
        let limit = (end + self.max_digits).min(data.len());
        end = required;
        while end < limit && data[end].is_ascii_digit() {
            end += 1;
        }
        if self.check_letters != 0 {
            let letter = *data.get(end)?;
            if !(64..128).contains(&letter) || self.check_letters & (1 << (letter - 64)) == 0 {
                return None;
            }
            end += 1;
        }
        if data.get(end).is_some_and(|&b| word(b)) {
            return None;
        }
        Some(end)
    }

    pub(super) fn emit<W: Write + ?Sized>(
        &self,
        data: &[u8],
        from: usize,
        stop: usize,
        covered: usize,
        out: &mut W,
    ) -> io::Result<usize> {
        let width = self.prefix + self.min_digits;
        let limit = stop.min((data.len() + 1).saturating_sub(width));
        let mut keep = from + covered;
        let mut remove = |start: usize| -> io::Result<()> {
            if let Some(end) = self.match_end(data, start) {
                if keep < start {
                    out.write_all(&data[keep..start])?;
                }
                keep = keep.max(end);
            }
            Ok(())
        };
        let mut cursor = from;
        // Delimiters are frequent in log lines. When densely packed, screen
        // eight candidate starts together using an unaligned byte copy.
        // A zero lane requires both a possible prefix and a possible initial
        // letter (or, when that varies, a possible decimal digit).
        // The full verifier still checks both before any byte is removed.
        if (self.filter != u8::MAX && limit >= from + 8)
            || (self.min_digits > 0
                && limit >= from + 128
                && memchr::memchr_iter(self.byte, &data[from + self.offset..][..128])
                    .nth(3)
                    .is_some())
        {
            const LOW: u64 = 0x7f7f7f7f7f7f7f7f;
            let target = u64::from_le_bytes([self.byte; 8]);
            let filter = u64::from_le_bytes([self.filter; 8]);
            let triggers = &data[from + self.offset..limit + self.offset];
            let (offset, check, mask) = match self.head.filter(|_| self.offset != 0) {
                Some(head) => (0, u64::from_le_bytes([head; 8]), 0xdfdfdfdfdfdfdfdf),
                None => (width - 1, 0x3030303030303030, 0xf0f0f0f0f0f0f0f0),
            };
            let other = &data[from + offset..limit + offset];
            for (a, b) in triggers.chunks_exact(8).zip(other.chunks_exact(8)) {
                let at = u64::from_le_bytes(a.try_into().unwrap()) ^ target;
                let diff =
                    (at & filter) | ((u64::from_le_bytes(b.try_into().unwrap()) ^ check) & mask);
                let mut candidates = !(((diff & LOW) + LOW) | diff | LOW);
                while candidates != 0 {
                    remove(cursor + candidates.trailing_zeros() as usize / 8)?;
                    candidates &= candidates - 1;
                }
                cursor += 8;
            }
        }
        if self.filter != u8::MAX {
            for start in cursor..limit {
                if (data[start + self.offset] ^ self.byte) & self.filter == 0 {
                    remove(start)?;
                }
            }
        } else if cursor < limit {
            for pos in
                memchr::memchr_iter(self.byte, &data[cursor + self.offset..limit + self.offset])
            {
                remove(cursor + pos)?;
            }
        }
        if keep < stop {
            out.write_all(&data[keep..stop])?;
        }
        Ok(keep.saturating_sub(stop))
    }
}
