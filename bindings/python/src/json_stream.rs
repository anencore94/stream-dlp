//! File-like callbacks for the blocking JSON transformer.
use pyo3::{
    prelude::*,
    types::{PyBytes, PyBytesMethods, PyInt},
};
use std::io::{self, BufReader, BufWriter, Read, Write};
use streamredact::JsonPlan;

struct Reader<'a, 'py>(&'a Bound<'py, PyAny>);
impl Read for Reader<'_, '_> {
    fn read(&mut self, dst: &mut [u8]) -> io::Result<usize> {
        let obj = self
            .0
            .call_method1("read", (dst.len(),))
            .map_err(io::Error::other)?;
        let data = obj
            .cast::<PyBytes>()
            .map_err(|_| io::Error::other("read must return bytes"))?
            .as_bytes();
        if data.len() > dst.len() {
            return Err(io::Error::other("oversized read"));
        }
        dst[..data.len()].copy_from_slice(data);
        Ok(data.len())
    }
}

struct Writer<'a, 'py>(&'a Bound<'py, PyAny>);
impl Write for Writer<'_, '_> {
    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        let result = self
            .0
            .call_method1("write", (PyBytes::new(self.0.py(), data),))
            .map_err(io::Error::other)?;
        let n = result
            .cast_exact::<PyInt>()
            .map_err(|_| io::Error::other("write must return an integer"))?
            .extract::<usize>()
            .map_err(io::Error::other)?;
        if n > data.len() {
            return Err(io::Error::other("oversized write"));
        }
        Ok(n)
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

pub(super) fn run(
    plan: &JsonPlan<'_>,
    source: &Bound<'_, PyAny>,
    sink: &Bound<'_, PyAny>,
) -> PyResult<(u64, u64)> {
    let mut input = BufReader::new(Reader(source));
    let mut output = BufWriter::new(Writer(sink));
    let result = plan
        .redact_json_stream(&mut input, &mut output)
        .and_then(|report| {
            output.flush()?;
            Ok((report.fields, report.replacements))
        });
    // A drop-time flush must never retry a failed write or publish a pending tail.
    let _ = output.into_parts();
    result.map_err(|err| {
        if err.get_ref().is_some_and(|inner| inner.is::<PyErr>()) {
            return *err.into_inner().unwrap().downcast::<PyErr>().unwrap();
        }
        err.into()
    })
}
