//! Exact specialization for a family of ASCII IDs with the same field layout.
use crate::Hit;
use std::collections::HashMap;

pub(crate) struct Identifiers {
    names: HashMap<Vec<u8>, usize>,
    width: usize,
    delimiter: u8,
    digits: usize,
}

fn word(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || byte == b'_'
}

impl Identifiers {
    // Accept a deliberately narrow grammar. Every other expression keeps
    // the general regex engine, including embedded flags and mixed layouts.
    pub(crate) fn compile(sources: &[String]) -> Option<Self> {
        let mut layout = None;
        let mut names = HashMap::new();
        for (rule, pattern) in sources.iter().enumerate() {
            let (prefix, count) = pattern
                .strip_prefix(r"\b")?
                .strip_suffix(r"}\b")?
                .split_once("[0-9]{")?;
            let (delimiter, name) = prefix.as_bytes().split_last()?;
            if !(1..=64).contains(&name.len())
                || !name.iter().copied().all(word)
                || !b"-_:/#".contains(delimiter)
                || !count.bytes().all(|b| b.is_ascii_digit())
            {
                return None;
            }
            let digits = count.parse::<usize>().ok()?;
            let shape = (name.len(), *delimiter, digits);
            if !(1..=64).contains(&digits) || layout.is_some_and(|l| l != shape) {
                return None;
            }
            layout = Some(shape);
            names.entry(name.to_ascii_lowercase()).or_insert(rule);
        }
        let (width, delimiter, digits) = layout?;
        Some(Self {
            names,
            width,
            delimiter,
            digits,
        })
    }

    pub(crate) fn find(&self, bytes: &[u8], cursor: usize) -> Option<Hit> {
        let offset = cursor + self.width;
        for pos in memchr::memchr_iter(self.delimiter, bytes.get(offset..)?) {
            let start = cursor + pos;
            let split = offset + pos;
            let end = split + 1 + self.digits;
            if end > bytes.len() {
                break;
            }
            // Dense near misses usually fail at the last digit or boundary.
            if !bytes[end - 1].is_ascii_digit()
                || bytes.get(end).is_some_and(|&b| word(b))
                || (start > 0 && word(bytes[start - 1]))
                || !bytes[split + 1..end - 1].iter().all(u8::is_ascii_digit)
            {
                continue;
            }
            let mut name = [0; 64];
            name[..self.width].copy_from_slice(&bytes[start..split]);
            name[..self.width].make_ascii_lowercase();
            if let Some(&rule) = self.names.get(&name[..self.width]) {
                return Some(Hit { rule, start, end });
            }
        }
        None
    }
}
