//! Adapt an application's private Rust hook to the Python gateway.
//!
//! The application builds a separate PyO3 module and exposes a factory that
//! returns [`NativeHook::new`]. Only Python bytes, strings, bools and None
//! cross the module boundary. The Rust trait object stays inside that wheel.
#![forbid(unsafe_code)]

use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
    types::{PyBytes, PyBytesMethods},
};
use std::panic::{RefUnwindSafe, catch_unwind};

pub use streamredact::hooks::{HookError, Protocol, RequestHook};

fn protocol(name: &str) -> PyResult<Protocol> {
    match name {
        "chat" => Ok(Protocol::Chat),
        "responses" => Ok(Protocol::Responses),
        "anthropic" => Ok(Protocol::Anthropic),
        _ => Err(PyValueError::new_err("unsupported gateway protocol")),
    }
}

/// An immutable, reusable extension object owned by the private Python module.
#[pyclass(frozen)]
pub struct NativeHook {
    inner: Box<dyn RequestHook + RefUnwindSafe>,
}

impl NativeHook {
    /// Wrap a trusted, thread-safe implementation with the gateway's byte API.
    pub fn new(hook: impl RequestHook + RefUnwindSafe + 'static) -> Self {
        Self {
            inner: Box::new(hook),
        }
    }
}

// An ordinary failure and a caught unwind both fail closed. Do not expose
// request bytes or private error details through the Python exception.
fn run<T: Send>(
    py: Python<'_>,
    f: impl FnOnce() -> Result<T, HookError> + Send + std::panic::UnwindSafe,
) -> PyResult<T> {
    py.detach(|| catch_unwind(f))
        .ok()
        .and_then(Result::ok)
        .ok_or_else(|| PyRuntimeError::new_err("native policy failed"))
}

#[pymethods]
impl NativeHook {
    /// Return None to preserve the original bytes, or an immutable replacement.
    fn rewrite<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        body: &Bound<'py, PyBytes>,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        let protocol = protocol(name)?;
        let bytes = body.as_bytes();
        run(py, || self.inner.rewrite(protocol, bytes))
            .map(|output| output.map(|data| PyBytes::new(py, &data)))
    }

    /// Veto the final body without modifying it.
    fn allow(&self, py: Python<'_>, name: &str, body: &Bound<'_, PyBytes>) -> PyResult<bool> {
        let protocol = protocol(name)?;
        let bytes = body.as_bytes();
        run(py, || self.inner.allow(protocol, bytes))
    }
}
