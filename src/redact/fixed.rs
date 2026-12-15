//! Short, equal-width ASCII literals with an optional bounded decimal suffix.
//! A shared mandatory byte makes a single pass sufficient even
//! for overlapping hits. All other layouts use the policy's regular matcher.
use super::Probe;
use std::io::{self, Write};

pub(crate) struct Fixed {
    offset: usize,
    byte: u8,
    head: Option<u8>,
    keys: Box<[u64]>,
    shift: u32,
    mask: u64,
    fold: u64,
    prefix: usize,
    min_digits: usize,
    max_digits: usize,
}

fn split(pattern: &str) -> Option<(&[u8], usize, usize)> {
    let (s, low, high) = if let Some(id) = pattern.strip_prefix(r"\b") {
        let (head, count) = id.strip_suffix(r"}\b")?.split_once("[0-9]{")?;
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
        (head, lo, hi)
    } else {
        (pattern, 0, 0)
    };
    if !(1..=8).contains(&s.len()) || !s.bytes().all(|b| word(b) || b"-:/#@!=,".contains(&b)) {
        return None;
    }
    Some((s.as_bytes(), low, high))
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
        let (first, min_digits, max_digits) = split(rules.first()?)?;
        let prefix = first.len();
        if probe.len != 1 || probe.offset >= prefix {
            return None;
        }
        let size = (rules.len() * 4).next_power_of_two();
        let mut table = Self {
            offset: probe.offset,
            byte: probe.bytes[0],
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
        for (index, rule) in rules.iter().enumerate() {
            let (bytes, min, max) = split(rule)?;
            if bytes.len() != prefix
                || (min, max) != (min_digits, max_digits)
                || bytes[probe.offset] != probe.bytes[0]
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
                }
            }
            if index != 0 && table.fold != fold {
                return None;
            }
            table.fold = fold;
            let key = pack(bytes) | fold;
            let slot = table.slot(key);
            table.keys[slot] = key;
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
        // A zero lane requires both the delimiter and a possible initial
        // letter (or, when that varies, a possible decimal digit).
        // The full verifier still checks both before any byte is removed.
        if self.min_digits > 0
            && limit >= from + 128
            && memchr::memchr_iter(self.byte, &data[from + self.offset..][..128])
                .nth(3)
                .is_some()
        {
            const LOW: u64 = 0x7f7f7f7f7f7f7f7f;
            let target = u64::from_le_bytes([self.byte; 8]);
            let triggers = &data[from + self.offset..limit + self.offset];
            let (offset, check, mask) = match self.head {
                Some(head) => (0, u64::from_le_bytes([head; 8]), 0xdfdfdfdfdfdfdfdf),
                None => (width - 1, 0x3030303030303030, 0xf0f0f0f0f0f0f0f0),
            };
            let other = &data[from + offset..limit + offset];
            for (a, b) in triggers.chunks_exact(8).zip(other.chunks_exact(8)) {
                let at = u64::from_le_bytes(a.try_into().unwrap()) ^ target;
                let diff = at | ((u64::from_le_bytes(b.try_into().unwrap()) ^ check) & mask);
                let mut candidates = !(((diff & LOW) + LOW) | diff | LOW);
                while candidates != 0 {
                    remove(cursor + candidates.trailing_zeros() as usize / 8)?;
                    candidates &= candidates - 1;
                }
                cursor += 8;
            }
        }
        if cursor < limit {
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
