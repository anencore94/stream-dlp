//! Negative filter for small policies with fixed-layout IDs. If a possible
//! match remains, the normal matcher still decides offsets, boundaries,
//! precedence, greedy gaps and checksums. Unsupported syntax opts out.
use crate::checksum;
use memchr::{memchr_iter, memchr2_iter};

pub(crate) struct Filter(Vec<Probe>);

struct Probe {
    literal: Box<[u8]>,
    anchor: usize,
    digits: usize,
    checked: bool,
}

impl Filter {
    pub(crate) fn compile(
        patterns: &[&str],
        pairs: &[(&str, &str, usize)],
        mask: u128,
    ) -> Option<Self> {
        if !(1..=4).contains(&(patterns.len() + pairs.len())) {
            return None;
        }
        let mut probes = Vec::new();
        for (rule, pattern) in patterns.iter().enumerate() {
            let pattern = pattern.strip_prefix(r"\b").unwrap_or(pattern);
            let pattern = pattern.strip_suffix(r"\b").unwrap_or(pattern);
            let (prefix, count) = pattern.strip_suffix('}')?.split_once("[0-9]{")?;
            // Only literal ASCII outside a character class. In particular,
            // reject escapes, inline flags, alternation and regex operators.
            if !(1..=64).contains(&prefix.len())
                || !prefix
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"_:/#-".contains(&b))
                || !count.bytes().all(|b| b.is_ascii_digit())
            {
                return None;
            }
            let digits = count.parse().ok()?;
            if !(1..=64).contains(&digits) {
                return None;
            }
            probes.push(Probe::new(prefix, digits, mask & (1 << rule) != 0));
        }
        for &(a, b, _) in pairs {
            // Both words occur in either order. Either word is a safe probe.
            probes.push(Probe::new(if a.len() >= b.len() { a } else { b }, 0, false));
        }
        Some(Self(probes))
    }

    pub(crate) fn possible(&self, bytes: &[u8]) -> bool {
        self.0.iter().any(|p| p.possible(bytes))
    }
}

impl Probe {
    fn new(s: &str, digits: usize, checked: bool) -> Self {
        let literal = s.as_bytes();
        let anchor = literal
            .iter()
            .rposition(|b| !b.is_ascii_alphabetic())
            .unwrap_or(0);
        Self {
            literal: literal.into(),
            anchor,
            digits,
            checked,
        }
    }

    fn possible(&self, bytes: &[u8]) -> bool {
        let width = self.literal.len() + self.digits;
        if bytes.len() < width {
            return false;
        }
        let anchor = self.literal[self.anchor];
        let search = &bytes[self.anchor..=bytes.len() - width + self.anchor];
        let verify = |start: usize| {
            let part = &bytes[start..start + width];
            let (prefix, digits) = part.split_at(self.literal.len());
            digits.last().is_none_or(u8::is_ascii_digit)
                && prefix.eq_ignore_ascii_case(&self.literal)
                && digits.iter().all(u8::is_ascii_digit)
                && (!self.checked || checksum::valid(part))
        };
        if anchor.is_ascii_alphabetic() {
            memchr2_iter(
                anchor.to_ascii_lowercase(),
                anchor.to_ascii_uppercase(),
                search,
            )
            .any(verify)
        } else {
            memchr_iter(anchor, search).any(verify)
        }
    }
}
