mod chat;

use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
    types::{PyBytes, PyBytesMethods},
};
use std::sync::Arc;
use stream_dlp::{Hit, Policy, Scan};

type HitTuple = (usize, usize, usize);

fn hit_tuple(hit: Hit) -> HitTuple {
    (hit.rule, hit.start, hit.end)
}

#[pyclass(frozen)]
struct Scanner(Arc<Policy>);

#[pymethods]
impl Scanner {
    #[new]
    #[pyo3(signature = (patterns, proximity, *, reference = false))]
    fn new(
        patterns: Vec<String>,
        proximity: Vec<(String, String, usize)>,
        reference: bool,
    ) -> PyResult<Self> {
        let patterns: Vec<_> = patterns.iter().map(String::as_str).collect();
        let proximity: Vec<_> = proximity
            .iter()
            .map(|(a, b, gap)| (a.as_str(), b.as_str(), *gap))
            .collect();
        let policy = if reference {
            Policy::compile_reference(&patterns, &proximity)
        } else {
            Policy::compile(&patterns, &proximity)
        };
        policy
            .map(|policy| Self(Arc::new(policy)))
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    /// Start an independent, incremental scan for one field.
    fn scan(&self) -> FieldScan {
        FieldScan(Some(self.0.scan_shared()))
    }

    /// Inspect a plain-text Chat Completions JSON envelope as bytes arrive.
    fn chat_stream(&self) -> ChatStream {
        ChatStream(Some(chat::Chat::new(Arc::clone(&self.0))))
    }

    fn scan_chunks(&self, py: Python<'_>, chunks: Vec<Bound<'_, PyBytes>>) -> Option<HitTuple> {
        let chunks: Vec<_> = chunks.iter().map(|chunk| chunk.as_bytes()).collect();
        py.detach(|| {
            let mut scan = self.0.scan();
            for chunk in chunks {
                if scan.push(chunk).is_some() {
                    break;
                }
            }
            scan.finish().map(hit_tuple)
        })
    }
}

/// Incremental scan for a single field. Create one with Scanner.scan().
#[pyclass(name = "Scan", module = "stream_dlp_native")]
struct FieldScan(Option<Scan<'static>>);

#[pymethods]
impl FieldScan {
    /// Push immutable bytes. A hit is final. None is provisional until finish().
    fn push(&mut self, py: Python<'_>, chunk: &Bound<'_, PyBytes>) -> PyResult<Option<HitTuple>> {
        let scan = self.0.as_mut().ok_or_else(finished_scan)?;
        let bytes = chunk.as_bytes();
        Ok(py.detach(|| scan.push(bytes)).map(hit_tuple))
    }

    /// Finalize this field, return its first hit or None, and close the scan.
    fn finish(&mut self, py: Python<'_>) -> PyResult<Option<HitTuple>> {
        let scan = self.0.take().ok_or_else(finished_scan)?;
        Ok(py.detach(move || scan.finish()).map(hit_tuple))
    }
}

/// `finish` returns `allow`, `match` or `defer`. A deferred request must be
/// evaluated by the parsed pre-call inspector before forwarding it.
#[pyclass(module = "stream_dlp_native")]
struct ChatStream(Option<chat::Chat>);

#[pymethods]
impl ChatStream {
    fn push(&mut self, py: Python<'_>, chunk: &Bound<'_, PyBytes>) -> PyResult<()> {
        let chat = self.0.as_mut().ok_or_else(finished_scan)?;
        let bytes = chunk.as_bytes();
        py.detach(|| chat.push(bytes));
        Ok(())
    }

    fn finish(&mut self) -> PyResult<&'static str> {
        self.0
            .take()
            .map(chat::Chat::finish)
            .ok_or_else(finished_scan)
    }
}

fn finished_scan() -> PyErr {
    PyRuntimeError::new_err("scan has already finished")
}

#[pymodule]
fn stream_dlp_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Scanner>()?;
    module.add_class::<FieldScan>()?;
    module.add_class::<ChatStream>()
}
