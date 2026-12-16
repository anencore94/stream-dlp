//! Exact trigger positions for small fragments on little-endian NEON.
use super::{Probe, StreamRedactor};
use std::io::{self, Write};

impl Probe {
    // Each low nibble selects at most one exact trigger. Empty slots
    // deliberately point to a byte with a different low nibble.
    pub(super) fn table(self) -> Option<[u8; 16]> {
        let mut table = [0; 16];
        table[0] = 1;
        for &b in &self.bytes[..self.len as usize] {
            let pos = usize::from(b & 15);
            if table[pos] & 15 == b & 15 {
                return None;
            }
            table[pos] = b;
        }
        Some(table)
    }

    // Collect a few delimiter positions in input order. Overflow returns
    // control to the regular scanner before anything has been written.
    #[inline(always)]
    fn positions<const N: usize>(
        self,
        data: &[u8],
        positions: &mut [u16; 32],
        table: &[u8; 16],
    ) -> Option<usize> {
        use std::arch::aarch64::*;
        debug_assert!(data.len() % 64 == 0 || (16..=32).contains(&data.len()));
        let mut n = 0;
        let [a, b, ..] = self.bytes;
        // SAFETY: the module is compiled only with NEON. The table is
        // exactly one vector and is indexed by each byte's low nibble.
        let select = |bytes: uint8x16_t| unsafe {
            let has = |x| vceqq_u8(bytes, vdupq_n_u8(x));
            let matched = match N {
                1 => has(a),
                2 => vorrq_u8(has(a), has(b)),
                _ => vceqq_u8(
                    bytes,
                    vqtbl1q_u8(vld1q_u8(table.as_ptr()), vandq_u8(bytes, vdupq_n_u8(15))),
                ),
            };
            vandq_u8(
                matched,
                vreinterpretq_u8_u64(vdupq_n_u64(0x8040201008040201)),
            )
        };
        if (16..=32).contains(&data.len()) {
            // The two loads may overlap. Align the resulting bitmaps with
            // the original bytes so a hit in the overlap is visited once.
            let shift = data.len() - 16;
            // SAFETY: Both 16-byte windows lie within the checked slice.
            let mut hits = unsafe {
                let mask = |i: usize| {
                    let bytes = vld1q_u8(data.as_ptr().add(i));
                    let selected = select(bytes);
                    let pair = vpadd_u8(vget_low_u8(selected), vget_high_u8(selected));
                    let quad = vpadd_u8(pair, pair);
                    vget_lane_u16::<0>(vreinterpret_u16_u8(vpadd_u8(quad, quad))) as u32
                };
                mask(0) | (mask(shift) << shift)
            };
            while hits != 0 {
                *positions.get_mut(n)? = hits.trailing_zeros() as u16;
                n += 1;
                hits &= hits - 1;
            }
            return Some(n);
        }
        for (index, block) in data.chunks_exact(64).enumerate() {
            // SAFETY: NEON is enabled at compile time. All four unaligned
            // loads fit in this block and the table has exactly 16 bytes.
            let mut hits = unsafe {
                let load = |pos: usize| {
                    let bytes = vld1q_u8(block.as_ptr().add(pos));
                    select(bytes)
                };
                let lo = vpaddq_u8(load(0), load(16));
                let hi = vpaddq_u8(load(32), load(48));
                let groups = vpaddq_u8(lo, hi);
                vget_lane_u64::<0>(vreinterpret_u64_u8(vpadd_u8(
                    vget_low_u8(groups),
                    vget_high_u8(groups),
                )))
            };
            while hits != 0 {
                *positions.get_mut(n)? = (index * 64 + hits.trailing_zeros() as usize) as u16;
                n += 1;
                hits &= hits - 1;
            }
        }
        Some(n)
    }
}

impl<P: std::ops::Deref<Target = crate::Policy>> StreamRedactor<P> {
    #[inline(always)]
    // The undecided length is either the trigger offset or the full
    // match width. For both layouts one trigger per new byte covers all
    // starts that will be settled, including those in the previous tail.
    pub(super) fn short<W: Write + ?Sized>(
        &mut self,
        probe: Probe,
        data: &[u8],
        out: &mut W,
    ) -> io::Result<bool> {
        let from = self.context;
        let mut n = self.buffer.len() - from;
        // With a full tail, scan the join. Otherwise scan the incoming
        // slice first so a clean read can skip copying it.
        let joined = n > probe.offset;
        let old = self.buffer.len();
        let scan = if joined {
            self.buffer.extend_from_slice(data);
            &self.buffer[from + probe.offset..][..data.len()]
        } else {
            data
        };
        // Only offsets within the fragment are recorded.
        const { assert!(super::JOIN <= u16::MAX as usize) };
        let mut positions = [0; 32];
        let found = match probe.len {
            1 => probe.positions::<1>(scan, &mut positions, &[0; 16]),
            2 => probe.positions::<2>(scan, &mut positions, &[0; 16]),
            _ => self
                .policy
                .fixed
                .as_ref()
                .and_then(|f| f.table.as_ref())
                .and_then(|table| probe.positions::<4>(scan, &mut positions, table)),
        };
        let Some(mut num) = found else {
            self.buffer.truncate(old);
            return Ok(false);
        };
        if !joined
            && self.covered == 0
            && (num == 0
                || ((num > 2 || data.len() <= 32)
                    && self.policy.fixed.as_ref().is_some_and(|f| {
                        f.reject_batch(&self.buffer[from..], data, &positions[..num])
                    })))
        {
            self.clean(n, data, out)?;
            return Ok(true);
        }
        // Do not rescan a whole fragment for a trigger near its end.
        // Keep a full tail when a start still needs bytes or right context.
        let width = self.policy.overlap;
        if !joined && num > 0 && usize::from(positions[num - 1]) + width >= data.len() + n {
            let decided = (data.len() + n).saturating_sub(width);
            if decided == 0 {
                return Ok(false);
            }
            while num > 0 && usize::from(positions[num - 1]) >= decided {
                num -= 1;
            }
            n = width;
        }
        if !joined {
            self.buffer.extend_from_slice(data);
        }
        let buf = &self.buffer;
        let mut keep = from + self.covered;
        for &pos in &positions[..num] {
            let start = from + usize::from(pos);
            let end = if let Some(f) = &self.policy.fixed {
                f.match_end(buf, start)
            } else if let Some(c) = &self.policy.columns {
                c.accepts(buf, start).then_some(start + self.policy.overlap)
            } else {
                unreachable!()
            };
            if let Some(end) = end {
                if keep < start {
                    out.write_all(&buf[keep..start])?;
                }
                keep = keep.max(end);
            }
        }
        // If the uncovered suffix has no trigger either, settle it in
        // this same write instead of trimming it in a separate pass.
        if joined
            && (num == 0 || data.len() == 32)
            && probe.absent(&buf[buf.len() - n + probe.offset..])
        {
            n = probe.offset;
        }
        let stop = buf.len() - n;
        if keep < stop {
            out.write_all(&buf[keep..stop])?;
        }
        self.covered = keep.saturating_sub(stop);
        self.retain_tail(n);
        Ok(true)
    }
}
