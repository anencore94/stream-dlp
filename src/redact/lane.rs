//! Scan one 32-byte fragment at a time.
use super::{Probe, StreamRedactor};
use std::io::{self, Write};

impl Probe {
    pub(crate) fn block(self) -> Option<(usize, [u8; 16])> {
        if self.offset >= 8 {
            return None;
        }
        Some((self.offset, self.table()?))
    }
    #[inline(always)]
    pub(super) fn tiny_absent(data: &[u8], table: &[u8; 16]) -> bool {
        use std::arch::aarch64::*;
        if data.len() == 1 {
            let b = data[0];
            return table[usize::from(b & 15)] != b;
        }
        let data = data.first_chunk::<8>().unwrap();
        // SAFETY: the input and table contain 8 and 16 bytes respectively.
        unsafe {
            let x = vld1_u8(data.as_ptr());
            let expected = vqtbl1_u8(vld1q_u8(table.as_ptr()), vand_u8(x, vdup_n_u8(15)));
            vmaxv_u8(vceq_u8(x, expected)) == 0
        }
    }
    #[inline(always)]
    fn mask32(data: &[u8; 32], table: &[u8; 16]) -> u32 {
        use std::arch::aarch64::*;

        // SAFETY: the slice contains both vectors. NEON is enabled.
        // The table is indexed by a low nibble. The full-byte equality
        // check rejects other bytes with the same low nibble.
        unsafe {
            let select = |bytes| {
                let hits = vceqq_u8(
                    bytes,
                    vqtbl1q_u8(vld1q_u8(table.as_ptr()), vandq_u8(bytes, vdupq_n_u8(15))),
                );
                vandq_u8(hits, vreinterpretq_u8_u64(vdupq_n_u64(0x8040201008040201)))
            };
            let lo = select(vld1q_u8(data.as_ptr()));
            let hi = select(vld1q_u8(data.as_ptr().add(16)));
            let pairs = vpaddq_u8(lo, hi);
            let quads = vpaddq_u8(pairs, pairs);
            vgetq_lane_u32::<0>(vreinterpretq_u32_u8(vpaddq_u8(quads, quads)))
        }
    }
}

impl<P: std::ops::Deref<Target = crate::Policy>> StreamRedactor<P> {
    #[inline(always)]
    pub(super) fn close_window(&mut self) {
        if self.window_len != 0 {
            self.buffer.truncate(self.window_len as usize);
            self.window_len = 0;
        }
    }

    #[inline(always)]
    pub(super) fn block32<W: Write + ?Sized>(
        &mut self,
        data: &[u8; 32],
        out: &mut W,
    ) -> io::Result<bool> {
        let Some((n, ref table)) = self.policy.block else {
            return Ok(false);
        };
        let mask = Probe::mask32(data, table);
        if n == 0 {
            return self.literal32(data, mask, out);
        }
        // Keep a fixed-size scratch window across pushes. Its first n+1
        // bytes are the original left context and pending prefix. Restore
        // the logical length before using any other scanner.
        if self.window_len == 0 {
            if self.buffer.len() != n + 1 || self.context != 1 || self.covered != 0 {
                return Ok(false);
            }
            self.buffer.resize(40, 0);
            self.window_len = (n + 1) as u8;
        }
        let buf = self.buffer.first_chunk_mut::<40>().unwrap();
        buf[n + 1..n + 33].copy_from_slice(data);
        let end = if mask != 0 {
            let pos = mask.trailing_zeros() as usize + 1;
            let width = self.policy.overlap;
            // One complete candidate can be verified in place. For a
            // burst or incomplete match, reject only known mismatches.
            // Return to the normal scanner before writing anything else.
            if mask & (mask - 1) != 0 || pos + width > 32 + n {
                let mut bits = mask;
                while bits != 0 {
                    let at = bits.trailing_zeros() as usize;
                    let invalid = if let Some(f) = &self.policy.fixed {
                        f.reject(&buf[1..=n], data, at)
                    } else {
                        self.policy
                            .columns
                            .as_ref()
                            .is_some_and(|c| !c.possible_head(buf[1 + at]))
                    };
                    if !invalid {
                        return Ok(false);
                    }
                    bits &= bits - 1;
                }
                None
            } else {
                let end = if let Some(f) = &self.policy.fixed {
                    f.match_end(&buf[..33 + n], pos)
                } else if let Some(c) = &self.policy.columns {
                    c.accepts(&buf[..33 + n], pos).then_some(pos + width)
                } else {
                    return Ok(false);
                };
                end.map(|v| (pos, v))
            }
        } else {
            None
        };
        self.failed = true;
        let covered = if let Some((pos, end)) = end {
            if pos > 1 {
                out.write_all(&buf[1..pos])?;
            }
            if end < 33 {
                out.write_all(&buf[end..33])?;
            }
            end.saturating_sub(33)
        } else {
            out.write_all(&buf[1..33])?;
            0
        };
        // All settled starts have their trigger in this fragment.
        // The next prefix must come from the original input.
        let word = u64::from_le_bytes(*data.last_chunk::<8>().unwrap()) >> ((7 - n) * 8);
        buf[..8].copy_from_slice(&word.to_le_bytes());
        if covered > 0 {
            self.covered = covered;
            self.close_window();
        }
        self.failed = false;
        Ok(true)
    }

    // No pending prefix is needed when the first byte is the trigger.
    // If it is late, save its position in the retained original suffix.
    #[inline(always)]
    fn literal32<W: Write + ?Sized>(
        &mut self,
        data: &[u8; 32],
        mask: u32,
        out: &mut W,
    ) -> io::Result<bool> {
        if self.literal_start != 0 {
            if mask != 0 {
                return Ok(false);
            }
            let Some(f) = &self.policy.fixed else {
                return Ok(false);
            };
            let pos = self.literal_start as usize;
            self.buffer.extend_from_slice(data);
            self.failed = true;
            if f.matches_key(&self.buffer[pos..]) {
                let mut block = *data;
                let before = u64::from_le_bytes(*self.buffer[1..].first_chunk::<8>().unwrap());
                let after = u64::from_le_bytes(*data.first_chunk::<8>().unwrap());
                // Deleting one width from [old width][32 new bytes]
                // leaves exactly 32 bytes. Only the prefix before the
                // match differs from the new fragment. pos includes one
                // context byte and is in 1..=8.
                let m = (1u64 << ((pos - 1) * 8)) - 1;
                block[..8].copy_from_slice(&((before & m) | (after & !m)).to_le_bytes());
                out.write_all(&block)?;
            } else {
                out.write_all(&self.buffer[1..])?;
            }
            self.buffer[0] = data[31];
            self.buffer.truncate(1);
            self.failed = false;
            self.literal_start = 0;
            return Ok(true);
        }

        if self.buffer.len() != 1 || self.context != 1 || self.covered != 0 {
            return Ok(false);
        }
        if mask != 0 {
            let at = mask.trailing_zeros() as usize;
            let width = self.policy.overlap;
            if mask & (mask - 1) != 0 {
                return Ok(false);
            }
            let Some(f) = self.policy.fixed.as_ref().filter(|f| f.literal()) else {
                return Ok(false);
            };
            if at + width < 32 {
                self.failed = true;
                if f.matches_key(&data[at..]) {
                    if at > 0 {
                        out.write_all(&data[..at])?;
                    }
                    out.write_all(&data[at + width..])?;
                } else {
                    out.write_all(data)?;
                }
                self.buffer[0] = data[31];
                self.failed = false;
                return Ok(true);
            } else {
                debug_assert!(width <= 8);
                self.failed = true;
                self.buffer.clear();
                if width == 8 {
                    out.write_all(&data[..24])?;
                    self.buffer.extend_from_slice(&data[23..]);
                } else {
                    out.write_all(&data[..32 - width])?;
                    self.buffer.extend_from_slice(&data[31 - width..]);
                }
                self.literal_start = (at + width - 31) as u8;
                self.failed = false;
                return Ok(true);
            }
        }

        self.failed = true;
        out.write_all(data)?;
        self.buffer[0] = data[31];
        self.failed = false;
        Ok(true)
    }
}
