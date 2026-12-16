mod chat;
mod json_escape;
mod tool_arguments;

use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
    types::{PyBytes, PyBytesMethods},
};
use std::sync::Arc;
use stream_dlp::{CodeIndex as NativeIndex, CodeScan, Hit, Policy, Scan};

type HitTuple = (usize, usize, usize);

fn hit_tuple(hit: Hit) -> HitTuple {
    (hit.rule, hit.start, hit.end)
}

#[pyclass(frozen)]
struct Scanner(Arc<Policy>);

#[pymethods]
impl Scanner {
    #[new]
    #[pyo3(signature = (patterns, proximity, *, reference = false, luhn = None))]
    fn new(
        patterns: Vec<String>,
        proximity: Vec<(String, String, usize)>,
        reference: bool,
        luhn: Option<Vec<usize>>,
    ) -> PyResult<Self> {
        let patterns: Vec<_> = patterns.iter().map(String::as_str).collect();
        let proximity: Vec<_> = proximity
            .iter()
            .map(|(a, b, gap)| (a.as_str(), b.as_str(), *gap))
            .collect();
        let indices = luhn.unwrap_or_default();
        if reference && !indices.is_empty() {
            return Err(PyValueError::new_err(
                "Luhn validation requires the production matcher",
            ));
        }
        let policy = if reference {
            Policy::compile_reference(&patterns, &proximity)
        } else {
            Policy::compile_with_luhn(&patterns, &proximity, &indices)
        };
        policy
            .map(|policy| Self(Arc::new(policy)))
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    /// Reuse this compiled policy for one independent deletion stream.
    fn redactor(&self) -> Redactor {
        Redactor(Some(self.0.redactor_shared()))
    }

    /// Start an independent, incremental scan for one field.
    fn scan(&self) -> FieldScan {
        FieldScan(Some(ActiveScan::Rules(self.0.scan_shared())))
    }

    /// Inspect proposed fields in a single, ordered session.
    fn turn_scan(&self) -> TurnScan {
        TurnScan(self.0.turn_scan())
    }

    /// Inspect a plain-text Chat Completions JSON envelope as bytes arrive.
    fn chat_stream(&self) -> ChatStream {
        ChatStream(Some(chat::Chat::new(Arc::clone(&self.0))))
    }

    fn scan_chunks(&self, py: Python<'_>, chunks: Vec<Bound<'_, PyBytes>>) -> Option<HitTuple> {
        inspect_chunks(py, ActiveScan::Rules(self.0.scan()), chunks)
    }
}

/// Bounded history of accepted fields. True means block the proposed field.
#[pyclass]
struct TurnScan(stream_dlp::TurnScan);

#[pymethods]
impl TurnScan {
    fn inspect(&mut self, py: Python<'_>, field: &Bound<'_, PyBytes>) -> bool {
        let bytes = field.as_bytes();
        py.detach(|| self.0.inspect(bytes))
    }

    #[getter]
    fn retained_bytes(&self) -> usize {
        self.0.retained_bytes()
    }
}

/// Local, immutable reference index for whitespace-insensitive code excerpts.
#[pyclass(frozen, module = "stream_dlp_native")]
struct CodeIndex(Arc<NativeIndex>);

#[pymethods]
impl CodeIndex {
    #[new]
    #[pyo3(signature = (sources, *, width = 64))]
    fn new(py: Python<'_>, sources: Vec<Bound<'_, PyBytes>>, width: usize) -> PyResult<Self> {
        let sources: Vec<_> = sources.iter().map(|s| s.as_bytes()).collect();
        py.detach(|| NativeIndex::compile(&sources, width))
            .map(|index| Self(Arc::new(index)))
            .map_err(|err| PyValueError::new_err(err.to_string()))
    }

    /// Heap storage owned by the index, excluding active scans and allocator overhead.
    #[getter]
    fn index_bytes(&self) -> usize {
        self.0.index_bytes()
    }

    /// Start a fresh code scan for one file or tool result.
    fn scan(&self) -> FieldScan {
        FieldScan(Some(ActiveScan::Code(self.0.scan_shared())))
    }

    /// Return (source_index, start_byte, exclusive_end_byte) or None.
    fn scan_chunks(&self, py: Python<'_>, chunks: Vec<Bound<'_, PyBytes>>) -> Option<HitTuple> {
        inspect_chunks(py, ActiveScan::Code(self.0.scan()), chunks)
    }
}

/// Optional token windows for consistently renamed code.
#[pyclass(frozen, module = "stream_dlp_native")]
struct RenameIndex(Arc<stream_dlp::RenameIndex>);

#[pymethods]
impl RenameIndex {
    #[new]
    #[pyo3(signature = (sources, *, tokens = 24))]
    fn new(py: Python<'_>, sources: Vec<Bound<'_, PyBytes>>, tokens: usize) -> PyResult<Self> {
        let sources: Vec<_> = sources.iter().map(|s| s.as_bytes()).collect();
        py.detach(|| stream_dlp::RenameIndex::compile(&sources, tokens))
            .map(|index| Self(Arc::new(index)))
            .map_err(|err| PyValueError::new_err(err.to_string()))
    }

    fn scan(&self) -> FieldScan {
        FieldScan(Some(ActiveScan::Rename(self.0.scan())))
    }

    fn scan_chunks(&self, py: Python<'_>, chunks: Vec<Bound<'_, PyBytes>>) -> Option<HitTuple> {
        inspect_chunks(py, ActiveScan::Rename(self.0.scan()), chunks)
    }
}

enum ActiveScan<'a> {
    Rename(stream_dlp::RenameScan),
    Rules(Scan<'a>),
    Code(CodeScan<'a>),
}

impl ActiveScan<'_> {
    fn push(&mut self, bytes: &[u8]) -> Option<Hit> {
        match self {
            Self::Rules(scan) => scan.push(bytes),
            Self::Code(scan) => scan.push(bytes),
            Self::Rename(scan) => scan.push(bytes),
        }
    }

    fn finish(self) -> Option<Hit> {
        match self {
            Self::Rules(scan) => scan.finish(),
            Self::Code(scan) => scan.finish(),
            Self::Rename(scan) => scan.finish(),
        }
    }
}

fn inspect_chunks(
    py: Python<'_>,
    mut scan: ActiveScan<'_>,
    chunks: Vec<Bound<'_, PyBytes>>,
) -> Option<HitTuple> {
    let chunks: Vec<_> = chunks.iter().map(|chunk| chunk.as_bytes()).collect();
    py.detach(move || {
        for chunk in chunks {
            if scan.push(chunk).is_some() {
                break;
            }
        }
        scan.finish().map(hit_tuple)
    })
}

/// Incremental scan for one field from Scanner.scan() or CodeIndex.scan().
#[pyclass(name = "Scan", module = "stream_dlp_native")]
struct FieldScan(Option<ActiveScan<'static>>);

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

/// Delete matches across immutable byte chunks of one field. Always call finish.
#[pyclass(module = "stream_dlp_native")]
struct Redactor(Option<stream_dlp::StreamRedactor<Arc<Policy>>>);

#[pymethods]
impl Redactor {
    #[new]
    fn new(patterns: Vec<String>) -> PyResult<Self> {
        if patterns.is_empty() {
            return Err(PyValueError::new_err("expected at least one pattern"));
        }
        Ok(Scanner::new(patterns, vec![], false, None)?.redactor())
    }
    /// Return settled bytes, possibly empty. Keep using the same output sink.
    fn push<'py>(
        &mut self,
        py: Python<'py>,
        chunk: &Bound<'_, PyBytes>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let stream = self.0.as_mut().ok_or_else(finished_scan)?;
        let data = chunk.as_bytes();
        let mut out = Vec::with_capacity(data.len());
        py.detach(|| stream.push(data, &mut out))?;
        Ok(PyBytes::new(py, &out))
    }
    /// Release the remaining bytes and close the field.
    fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let stream = self.0.take().ok_or_else(finished_scan)?;
        let mut out = Vec::new();
        py.detach(|| stream.finish(&mut out))?;
        Ok(PyBytes::new(py, &out))
    }
    #[getter]
    fn retained_bytes(&self) -> PyResult<usize> {
        Ok(self.0.as_ref().ok_or_else(finished_scan)?.retained_bytes())
    }
}

fn finished_scan() -> PyErr {
    PyRuntimeError::new_err("scan has already finished")
}

/// Return a comparison-only NFKC view of a complete Unicode field.
#[pyfunction]
fn normalize_for_match(py: Python<'_>, text: &str) -> String {
    py.detach(|| stream_dlp::normalize_for_match(text))
}

/// Names of the built-in rule packs.
#[pyfunction]
fn preset_names() -> Vec<&'static str> {
    stream_dlp::presets::NAMES.to_vec()
}

/// Rules in a built-in pack as `(name, pattern, luhn)` tuples.
#[pyfunction]
fn preset_rules(name: &str) -> PyResult<Vec<(&'static str, &'static str, bool)>> {
    stream_dlp::presets::rules(name)
        .map(|rules| rules.iter().map(|r| (r.name, r.pattern, r.luhn)).collect())
        .ok_or_else(|| PyValueError::new_err("unknown preset name"))
}

/// Ordered keys and values, or None when the full Python JSON decoder is needed.
#[pyfunction]
fn _tool_string_fields<'a>(
    py: Python<'_>,
    text: &'a str,
) -> Option<Vec<std::borrow::Cow<'a, str>>> {
    py.detach(|| tool_arguments::fields(text))
}

#[pymodule]
fn stream_dlp_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(normalize_for_match, module)?)?;
    module.add_function(wrap_pyfunction!(_tool_string_fields, module)?)?;
    module.add_function(wrap_pyfunction!(preset_names, module)?)?;
    module.add_function(wrap_pyfunction!(preset_rules, module)?)?;
    module.add_class::<Scanner>()?;
    module.add_class::<Redactor>()?;
    module.add_class::<TurnScan>()?;
    module.add_class::<CodeIndex>()?;
    module.add_class::<RenameIndex>()?;
    module.add_class::<FieldScan>()?;
    module.add_class::<ChatStream>()
}
