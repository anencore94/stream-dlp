//! Import-free ABI v1. One instance owns one field and staging area.
use super::{CAP, Field, Hit, MAX_FIELD, Rules};
use std::cell::RefCell;

const ERROR: i32 = -1;

#[derive(Default)]
struct State {
    rules: Option<Rules>,
    field: Option<Field>,
    result: Option<(u32, Hit)>,
}

thread_local! {
    static BUFFER: RefCell<Box<[u8]>> = RefCell::new(vec![0; CAP].into_boxed_slice());
    static STATE: RefCell<State> = RefCell::new(State::default());
}

#[unsafe(no_mangle)]
pub extern "C" fn dlp_version() -> u32 {
    1
}

#[unsafe(no_mangle)]
pub extern "C" fn dlp_buffer() -> usize {
    BUFFER.with_borrow_mut(|buf| buf.as_mut_ptr() as usize)
}

#[unsafe(no_mangle)]
pub extern "C" fn dlp_configure(len: usize) -> i32 {
    STATE.with_borrow_mut(|s| {
        *s = State::default();
        s.rules = BUFFER.with_borrow_mut(|buf| {
            let rules = buf.get(..len).and_then(Rules::compile);
            buf.fill(0);
            rules
        });
        if s.rules.is_some() { 0 } else { ERROR }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn dlp_begin() -> i32 {
    STATE.with_borrow_mut(|s| {
        s.result = None;
        if s.field.take().is_some() {
            return ERROR;
        }
        let Some(rules) = &s.rules else { return ERROR };
        s.field = Some(rules.begin());
        0
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn dlp_push(len: usize) -> i32 {
    STATE.with_borrow_mut(|s| {
        let Some(field) = s.field.as_mut() else {
            return ERROR;
        };
        if len > CAP || len > MAX_FIELD - field.len {
            s.field = None;
            return ERROR;
        }

        BUFFER.with_borrow_mut(|buf| {
            let part = &mut buf[..len];
            field.push(part);
            part.fill(0);
        });
        0
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn dlp_finish() -> i32 {
    STATE.with_borrow_mut(|s| {
        s.result = None;
        let Some(field) = s.field.take() else {
            return ERROR;
        };
        s.result = field.finish();
        if s.result.is_some() { 1 } else { 0 }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn dlp_result(index: u32) -> i32 {
    STATE.with_borrow(|s| match s.result {
        Some((family, hit)) => match index {
            0 => family as i32,
            1 => hit.rule as i32,
            2 => hit.start as i32,
            3 => hit.end as i32,
            _ => ERROR,
        },
        None => ERROR,
    })
}

/// Offline lab only. The first 4096 bytes hold one field. Each push
/// records two little-endian u16 values (written so far, retained).
/// The return value includes finish. The trace never leaves the browser.
#[cfg(feature = "lab")]
#[unsafe(no_mangle)]
pub extern "C" fn dlp_preview(len: usize, chunk: usize) -> i32 {
    preview(len, chunk, false)
}

/// Lab-only fixed marker. One input byte can expand to four output bytes.
/// Place the trace after the maximum output so expansion cannot overwrite it.
#[cfg(feature = "lab")]
#[unsafe(no_mangle)]
pub extern "C" fn dlp_preview_marker(len: usize, chunk: usize) -> i32 {
    preview(len, chunk, true)
}

#[cfg(feature = "lab")]
fn preview(len: usize, chunk: usize, mark: bool) -> i32 {
    if len > 4096 || !(1..=4096).contains(&chunk) {
        return ERROR;
    }
    STATE.with_borrow(|s| {
        let Some(rules) = &s.rules else { return ERROR };
        if s.field.is_some() || rules.exact.is_some() || rules.renamed.is_some() {
            return ERROR;
        }
        BUFFER.with_borrow_mut(|buf| {
            let (field, trace) = buf.split_at_mut(if mark { 16384 } else { 4096 });
            let mut out = Vec::with_capacity(len);
            trace.fill(0);
            // Both stream types expose push and finish, with different finish results.
            macro_rules! record {
                ($stream:expr) => {{
                    let mut stream = $stream;
                    for (part, row) in field[..len].chunks(chunk).zip(trace.chunks_mut(4)) {
                        if stream.push(part, &mut out).is_err() {
                            return ERROR;
                        }
                        row[..2].copy_from_slice(&(out.len() as u16).to_le_bytes());
                        row[2..].copy_from_slice(&(stream.retained_bytes() as u16).to_le_bytes());
                    }
                    if stream.finish(&mut out).is_err() || out.len() > field.len() {
                        return ERROR;
                    }
                }};
            }
            if mark {
                record!(rules.patterns.replacer_shared(b"[ID]"));
            } else {
                record!(rules.patterns.redactor());
            }
            field.fill(0);
            field[..out.len()].copy_from_slice(&out);
            out.len() as i32
        })
    })
}
