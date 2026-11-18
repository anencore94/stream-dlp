use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyBytes, PyBytesMethods},
};
use stream_dlp::Policy;

#[pyclass(frozen)]
struct Scanner(Policy);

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
            .map(Self)
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    fn scan_chunks(
        &self,
        py: Python<'_>,
        chunks: Vec<Bound<'_, PyBytes>>,
    ) -> Option<(usize, usize, usize)> {
        let chunks: Vec<_> = chunks.iter().map(|chunk| chunk.as_bytes()).collect();
        py.detach(|| {
            let mut scan = self.0.scan();
            for chunk in chunks {
                if scan.push(chunk).is_some() {
                    break;
                }
            }
            scan.finish().map(|hit| (hit.rule, hit.start, hit.end))
        })
    }
}

#[pymodule]
fn stream_dlp_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Scanner>()
}
