//! Exact trigger positions for small fragments on little-endian NEON.
use super::{Probe, Redactor};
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
    fn positions<const N: usize>(
        self,
        data: &[u8],
        positions: &mut [usize; 16],
        table: &[u8; 16],
    ) -> Option<usize> {
        use std::arch::aarch64::*;
        debug_assert_eq!(data.len() % 64, 0);
        let mut n = 0;
        let [a, b, ..] = self.bytes;
        for (index, block) in data.chunks_exact(64).enumerate() {
            // SAFETY: NEON is enabled at compile time. All four unaligned
            // loads fit in this block and the table has exactly 16 bytes.
            let mut hits = unsafe {
                let select = |pos: usize| {
                    let bytes = vld1q_u8(block.as_ptr().add(pos));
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
                let lo = vpaddq_u8(select(0), select(16));
                let hi = vpaddq_u8(select(32), select(48));
                let groups = vpaddq_u8(lo, hi);
                vget_lane_u64::<0>(vreinterpret_u64_u8(vpadd_u8(
                    vget_low_u8(groups),
                    vget_high_u8(groups),
                )))
            };
            while hits != 0 {
                *positions.get_mut(n)? = index * 64 + hits.trailing_zeros() as usize;
                n += 1;
                hits &= hits - 1;
            }
        }
        Some(n)
    }
}

impl Redactor<'_> {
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
        let n = self.buffer.len() - from;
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
        let mut positions = [0; 16];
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
        let Some(num) = found else {
            self.buffer.truncate(old);
            return Ok(false);
        };
        if !joined
            && self.covered == 0
            && (num == 0
                || (num > 2
                    && self
                        .policy
                        .fixed
                        .as_ref()
                        .is_some_and(|f| f.invalid_digits(n, data, &positions[..num]))))
        {
            self.clean(n, data, out)?;
            return Ok(true);
        }
        // A late trigger still needs bytes or right context. Hand the
        // entire fragment back without committing any output.
        if !joined && num > 0 && positions[num - 1] + self.policy.overlap >= data.len() + n {
            return Ok(false);
        }
        if !joined {
            self.buffer.extend_from_slice(data);
        }
        let buf = &self.buffer;
        let mut keep = from + self.covered;
        for &pos in &positions[..num] {
            let start = from + pos;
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
        let stop = buf.len() - n;
        if keep < stop {
            out.write_all(&buf[keep..stop])?;
        }
        self.covered = keep.saturating_sub(stop);
        self.buffer.copy_within(stop - 1.., 0);
        self.buffer.truncate(n + 1);
        self.context = 1;
        if joined && num == 0 {
            self.trim(out)?;
        }
        Ok(true)
    }
}
