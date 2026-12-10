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
