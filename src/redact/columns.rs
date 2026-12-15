//! Fixed-width alternatives compiled from the parsed regex tree. At each
//! position, disjoint byte sets get distinct codes. Equal sets share a code.
//! Looking up the whole tuple preserves correlations between positions.
//! Unsupported or overly large expansions fall back to the policy matcher.
use super::{
    Probe,
    screen::{Column, Screen},
};
use regex_syntax::hir::{Class, Hir, HirKind, Look};
use std::io::{self, Write};

pub(crate) const MAX_WIDTH: usize = 16;
const MAX_ROWS: usize = 512;

#[derive(Clone, Copy, Default, PartialEq, Eq)]
struct Set([u64; 4]);

impl Set {
    fn insert(&mut self, b: u8) {
        self.0[b as usize / 64] |= 1 << (b % 64);
    }

    fn bytes(&self) -> impl Iterator<Item = u8> + '_ {
        (0..=255u8).filter(|&b| self.0[b as usize / 64] & (1 << (b % 64)) != 0)
    }
}

type Row = Vec<Set>;

fn append(rows: &mut Vec<Row>, suffix: &[Row]) -> Option<()> {
    if rows.len() * suffix.len() > MAX_ROWS {
        return None;
    }
    let mut joined = Vec::with_capacity(rows.len() * suffix.len());
    for row in rows.iter() {
        for tail in suffix {
            if row.len() + tail.len() > MAX_WIDTH {
                return None;
            }
            joined.push([row.as_slice(), tail].concat());
        }
    }
    *rows = joined;
    Some(())
}

fn expand(h: &Hir) -> Option<Vec<Row>> {
    match h.kind() {
        HirKind::Empty => Some(vec![vec![]]),
        HirKind::Literal(lit) => Some(vec![
            lit.0
                .iter()
                .map(|&b| {
                    let mut set = Set::default();
                    set.insert(b);
                    set
                })
                .collect(),
        ]),
        HirKind::Class(Class::Bytes(set)) => {
            let mut column = Set::default();
            for range in set.ranges() {
                for b in range.start()..=range.end() {
                    column.insert(b);
                }
            }
            Some(vec![vec![column]])
        }
        HirKind::Capture(c) => expand(&c.sub),
        HirKind::Repetition(r) if r.max == Some(r.min) && r.min <= MAX_WIDTH as u32 => {
            let tail = expand(&r.sub)?;
            let mut rows = vec![vec![]];
            for _ in 0..r.min {
                append(&mut rows, &tail)?;
            }
            Some(rows)
        }
        HirKind::Concat(parts) => sequence(parts),
        HirKind::Alternation(parts) => {
            let mut rows = vec![];
            for part in parts {
                let tail = expand(part)?;
                if rows.len() + tail.len() > MAX_ROWS {
                    return None;
                }
                rows.extend(tail);
            }
            Some(rows)
        }
        _ => None,
    }
}

fn sequence(parts: &[Hir]) -> Option<Vec<Row>> {
    let mut rows = vec![vec![]];
    for part in parts {
        append(&mut rows, &expand(part)?)?;
    }
    Some(rows)
}

pub(crate) struct Columns {
    codes: Box<[[u32; 256]]>,
    valid: Box<[u64]>,
    screen: Screen,
    left: bool,
    right: bool,
    pub(crate) probe: Probe,
}

fn word(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

impl Columns {
    pub(crate) fn compile(patterns: &[Hir], width: usize) -> Option<Box<Self>> {
        if patterns.is_empty() || width > MAX_WIDTH {
            return None;
        }
        let mut rows = vec![];
        let mut edges = None;
        for h in patterns {
            let mut parts = match h.kind() {
                HirKind::Concat(parts) => parts.as_slice(),
                _ => std::slice::from_ref(h),
            };
            let boundary = |p: &Hir| matches!(p.kind(), HirKind::Look(Look::WordAscii));
            let left = boundary(parts.first()?);
            parts = &parts[usize::from(left)..];
            let right = boundary(parts.last()?);
            parts = &parts[..parts.len() - usize::from(right)];
            if edges
                .replace((left, right))
                .is_some_and(|old| old != (left, right))
            {
                return None;
            }
            let alternatives = sequence(parts)?;
            if rows.len() + alternatives.len() > MAX_ROWS {
                return None;
            }
            rows.extend(alternatives);
        }
        let (left, right) = edges?;
        if rows.iter().any(|row| row.len() != width) {
            return None;
        }
        // Each distinct set needs only enough bits to encode its index.
        // An invalid byte anywhere sets the high bit.
        let mut codes = vec![[u32::MAX; 256]; width].into_boxed_slice();
        let mut keys = vec![0u32; rows.len()];
        let mut bits = 0;
        let mut best = None;
        for (i, table) in codes.iter_mut().enumerate() {
            let mut sets = vec![];
            for (row, key) in rows.iter().zip(&mut keys) {
                let set = row[i];
                let index = if let Some(index) = sets.iter().position(|s| *s == set) {
                    index
                } else {
                    let index = sets.len();
                    if index >= 256 || bits + (index + 1).next_power_of_two().ilog2() > 16 {
                        return None;
                    }
                    for b in set.bytes() {
                        if table[b as usize] != u32::MAX
                            || (((left && i == 0) || (right && i + 1 == width)) && !word(b))
                        {
                            return None;
                        }
                        table[b as usize] = (index as u32) << bits;
                    }
                    sets.push(set);
                    index
                };
                *key |= (index as u32) << bits;
            }
            bits += sets.len().next_power_of_two().ilog2();
            let mut p = Probe {
                offset: i,
                bytes: [0; 4],
                len: 0,
            };
            for (b, &code) in table.iter().enumerate() {
                if code != u32::MAX {
                    p.bytes[p.len as usize] = b as u8;
                    p.len += 1;
                    if p.len > 2 {
                        break;
                    }
                }
            }
            if (1..=2).contains(&p.len) {
                let rank = (
                    !p.bytes[..p.len as usize]
                        .iter()
                        .all(u8::is_ascii_punctuation),
                    p.len,
                );
                if best.is_none_or(|(prev, _)| rank < prev) {
                    best = Some((rank, p));
                }
            }
        }
        let mut columns = vec![];
        for (at, table) in codes.iter().enumerate() {
            columns.push(Column::common(
                at,
                (0..=255u8).filter(|&b| table[b as usize] != u32::MAX),
            )?);
        }
        if columns.len() < 2 {
            return None;
        }
        columns.sort_by_key(|col| std::cmp::Reverse(col.score()));
        let screen = Screen(columns[0], columns[1]);
        let mut valid = vec![0u64; (1usize << bits).div_ceil(64)].into_boxed_slice();
        for key in keys {
            valid[key as usize / 64] |= 1 << (key % 64);
        }
        Some(Box::new(Self {
            codes,
            valid,
            left,
            right,
            probe: best?.1,
            screen,
        }))
    }

    #[inline(always)]
    fn accepts(&self, data: &[u8], start: usize) -> bool {
        let end = start + self.codes.len();
        if (self.left && start > 0 && word(data[start - 1]))
            || (self.right && data.get(end).is_some_and(|&b| word(b)))
        {
            return false;
        }
        let span = &data[start..end];
        let mut key = 0;
        let mut cols = self.codes.chunks_exact(4);
        let mut bytes = span.chunks_exact(4);
        for (codes, chunk) in cols.by_ref().zip(bytes.by_ref()) {
            key |= codes[0][chunk[0] as usize]
                | codes[1][chunk[1] as usize]
                | codes[2][chunk[2] as usize]
                | codes[3][chunk[3] as usize];
        }
        for (table, &b) in cols.remainder().iter().zip(bytes.remainder()) {
            key |= table[b as usize];
        }
        key != u32::MAX && self.valid[key as usize / 64] & (1 << (key % 64)) != 0
    }

    pub(super) fn emit<W: Write + ?Sized>(
        &self,
        data: &[u8],
        from: usize,
        stop: usize,
        covered: usize,
        out: &mut W,
    ) -> io::Result<usize> {
        let mut keep = from + covered;
        let limit = stop.min((data.len() + 1).saturating_sub(self.codes.len()));
        if from < limit {
            // Keep the scan independent of the writer and key lookups.
            // Flush bounded batches in original order, including overlaps.
            let mut positions = [0usize; 32];
            let mut n = 0;
            let mut process = |positions: &[usize]| -> io::Result<()> {
                for &start in positions {
                    if self.accepts(data, start) {
                        if keep < start {
                            out.write_all(&data[keep..start])?;
                        }
                        keep = keep.max(start + self.codes.len());
                    }
                }
                Ok(())
            };
            self.screen.scan(data, from, limit, |pos| {
                positions[n] = pos;
                n += 1;
                if n == positions.len() {
                    process(&positions)?;
                    n = 0;
                }
                Ok(())
            })?;
            process(&positions[..n])?;
        }
        if keep < stop {
            out.write_all(&data[keep..stop])?;
        }
        Ok(keep.saturating_sub(stop))
    }
}
