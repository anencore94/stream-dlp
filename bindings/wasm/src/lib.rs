//! Single-owner, import-free field scanner. See docs/go-wasm.md for ABI v1.
//! The host writes to a fixed staging area and copies the verdict before reuse.
use serde::Deserialize;
use std::{cell::RefCell, sync::Arc};
use stream_dlp::{CodeIndex, CodeScan, Hit, Policy, RenameIndex, RenameScan, Scan};

const CAP: usize = 65536;
const MAX_FIELD: usize = 16 * 1024 * 1024;
const ERROR: i32 = -1;

#[derive(Deserialize, Default)]
#[serde(deny_unknown_fields, default)]
struct Config {
    dlp_patterns: Vec<String>,
    dlp_proximity: Vec<(String, String, usize)>,
    dlp_luhn: Vec<usize>,
    dlp_code_sources: Vec<String>,
    dlp_code_width: Option<usize>,
    dlp_rename_tokens: Option<usize>,
}

struct Rules {
    patterns: Arc<Policy>,
    exact: Option<Arc<CodeIndex>>,
    renamed: Option<Arc<RenameIndex>>,
}

impl Rules {
    fn compile(bytes: &[u8]) -> Option<Self> {
        let config: Config = serde_json::from_slice(bytes).ok()?;
        let patterns: Vec<_> = config.dlp_patterns.iter().map(String::as_str).collect();
        let pairs: Vec<_> = config
            .dlp_proximity
            .iter()
            .map(|(a, b, n)| (a.as_str(), b.as_str(), *n))
            .collect();
        let sources: Vec<_> = config
            .dlp_code_sources
            .iter()
            .map(String::as_bytes)
            .collect();
        if sources.is_empty()
            && (config.dlp_code_width.is_some()
                || config.dlp_rename_tokens.is_some()
                || (patterns.is_empty() && pairs.is_empty()))
        {
            return None;
        }
        let patterns =
            Arc::new(Policy::compile_with_luhn(&patterns, &pairs, &config.dlp_luhn).ok()?);
        let exact = if sources.is_empty() {
            None
        } else {
            Some(Arc::new(
                CodeIndex::compile(&sources, config.dlp_code_width.unwrap_or(64)).ok()?,
            ))
        };
        let renamed = match config.dlp_rename_tokens {
            Some(n) => Some(Arc::new(RenameIndex::compile(&sources, n).ok()?)),
            None => None,
        };
        Some(Self {
            patterns,
            exact,
            renamed,
        })
    }

    fn begin(&self) -> Field {
        Field {
            patterns: self.patterns.scan_shared(),
            exact: self.exact.as_ref().map(CodeIndex::scan_shared),
            renamed: self.renamed.as_ref().map(RenameIndex::scan),
            len: 0,
        }
    }
}

struct Field {
    patterns: Scan<'static>,
    exact: Option<CodeScan<'static>>,
    renamed: Option<RenameScan>,
    len: usize,
}

impl Field {
    fn finish(self) -> Option<(u32, Hit)> {
        [
            self.patterns.finish(),
            self.exact.and_then(CodeScan::finish),
            self.renamed.and_then(RenameScan::finish),
        ]
        .into_iter()
        .enumerate()
        .filter_map(|(family, hit)| hit.map(|h| (family as u32, h)))
        .min_by_key(|(family, h)| (h.start, *family, h.rule))
    }
}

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
        field.len += len;
        BUFFER.with_borrow_mut(|buf| {
            let part = &mut buf[..len];
            field.patterns.push(part);
            if let Some(exact) = &mut field.exact {
                exact.push(part);
            }
            if let Some(rename) = &mut field.renamed {
                rename.push(part);
            }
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
