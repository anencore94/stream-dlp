//! Verification for opt-in card-number patterns. The regex defines the format.
use crate::Hit;
use regex::bytes::Regex;

pub(crate) fn valid(bytes: &[u8]) -> bool {
    let mut count = 0;
    let mut sum = 0u32;
    for &b in bytes.iter().rev() {
        match b {
            b' ' | b'-' => continue,
            b'0'..=b'9' => {
                let mut digit = u32::from(b - b'0');
                if count % 2 == 1 {
                    digit *= 2;
                    if digit > 9 {
                        digit -= 9;
                    }
                }
                sum += digit;
                count += 1;
            }
            _ => return false,
        }
    }
    (13..=19).contains(&count) && sum % 10 == 0
}

pub(crate) struct Checked {
    pub(crate) rules: Vec<Regex>,
    pub(crate) mask: u128,
}

impl Checked {
    pub(crate) fn verify(&self, bytes: &[u8], first: Hit) -> Option<Hit> {
        if self.mask & (1 << first.rule) == 0 || valid(&bytes[first.start..first.end]) {
            return Some(first);
        }
        // Only an invalid first match pays for per-rule searching. A different
        // rule may match the same start or a substring of the rejected number.
        let mut best: Option<Hit> = None;
        for (rule, regex) in self.rules.iter().enumerate() {
            let mut cursor = first.start + usize::from(rule == first.rule);
            while let Some(found) = regex.find_at(bytes, cursor) {
                if best.is_some_and(|hit| hit.start <= found.start()) {
                    break;
                }
                if self.mask & (1 << rule) == 0 || valid(found.as_bytes()) {
                    best = Some(Hit {
                        rule,
                        start: found.start(),
                        end: found.end(),
                    });
                    break;
                }
                cursor = found.start() + 1;
            }
        }
        best
    }
}
