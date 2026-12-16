//! Synthetic byte markers for the integration tests. No company code belongs here.
//! These replacements also affect JSON keys and miss escaped spellings. Parse
//! JSON inside your hook when a policy depends on decoded values or field paths.
use memchr::{memchr2_iter, memmem};
use pyo3::prelude::*;
use streamredact_hook_sdk::{HookError, NativeHook, Protocol, RequestHook};

struct CompanyRules;

impl RequestHook for CompanyRules {
    fn rewrite(&self, _: Protocol, body: &[u8]) -> Result<Option<Vec<u8>>, HookError> {
        let mut output = Vec::new();
        let mut start = 0;
        for i in memchr2_iter(b'P', b'I', body) {
            if i < start {
                continue;
            }
            let (marker, replacement): (&[u8], &[u8]) = if body[i..].starts_with(b"PRIVATE_LABEL") {
                (b"PRIVATE_LABEL", b"[removed]")
            } else if body[i..].starts_with(b"INJECT_DLP") {
                // Negative control: the gateway must inspect the replacement.
                (b"INJECT_DLP", b"DEMO-123456")
            } else {
                continue;
            };
            output.extend_from_slice(&body[start..i]);
            output.extend_from_slice(replacement);
            start = i + marker.len();
        }
        if start == 0 {
            return Ok(None);
        }
        output.extend_from_slice(&body[start..]);
        Ok(Some(output))
    }

    fn allow(&self, _: Protocol, body: &[u8]) -> Result<bool, HookError> {
        Ok(memmem::find(body, b"DENY_NATIVE").is_none())
    }
}

#[pyfunction]
fn create_hook() -> NativeHook {
    NativeHook::new(CompanyRules)
}

#[pymodule]
fn private_policy(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(create_hook, module)?)
}
