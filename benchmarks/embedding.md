# Embedded scanner performance

A coding agent reads a large tool result in 4 KiB chunks. Most files are public. A restricted excerpt can begin at the very end of a read or contain long runs of whitespace. Hold the result until the field is complete. The [Rust differential tests](../tests/fast_paths.rs) compare large blocks with tiny, unfiltered pushes. [Go](../bindings/go/engine_test.go) and [Node](../bindings/wasm/test.mjs) overwrite their read buffers immediately after each push and verify the same final range.

## How the work changed

- For small sets of literal prefixes followed by a fixed number of ASCII digits, the Rust core can reject impossible candidates using byte searches. For proximity rules it checks a required word. The original matcher decides the result whenever a candidate survives. Unsupported layouts use the original matcher throughout.
- An exact source excerpt must contain each byte common to every indexed window. If those tests are inconclusive, a pair of adjacent non-space bytes absent from the normalized reference corpus proves that no excerpt crosses that pair. Skipping requires a chain of such cuts closer together than the window width. A collision can only force more inspection. This adds a fixed 2 KiB pair table per exact index.
- A renamed excerpt must contain the fixed tokens common to its eligible windows. Variable names cannot serve as evidence for skipping. Both indices keep enough complete bytes or tokens at the edges to handle continued input. Uncertain cases, including long stretches of whitespace, fall back to the full scan.
- Go and Node coalesce small reads in the existing 64 KiB module staging area. They copy input during the call, consume full blocks immediately and flush the final partial block on finish. The optimized WASM build uses SIMD. The Go engine keeps its cancellation checks, isolation and memory limits.

## Go field measurements

Comparison against [c691fe7](https://github.com/anencore94/streamredact/commit/c691fe7d5c7765fd7b79696330c1dc3eff3c2412), Apple M2, macOS arm64, Go 1.27.4, Rust 1.100.0. Each timing is the median of three Go benchmark means with a 300 ms target per run. The inputs are synthetic and allowed. See the raw [baseline](results/embedding/before.txt) and [optimized](results/embedding/after.txt) output.

| Input and policy | Before | After | Speedup |
| --- | ---: | ---: | ---: |
| 1 KiB log, mixed | 111 µs | 12 µs | 9.4× |
| 64 KiB log, mixed | 6.43 ms | 0.211 ms | 30.5× |
| 1 MiB log, single pattern | 5.74 ms | 0.556 ms | 10.3× |
| 1 MiB log, mixed | 102.82 ms | 3.39 ms | 30.4× |
| 1 MiB log, mixed, 4 KiB reads | 105.45 ms | 3.37 ms | 31.3× |
| 1 MiB prose, mixed | 108.20 ms | 7.38 ms | 14.7× |
| 1 MiB source with near misses, mixed | 156.36 ms | 16.06 ms | 9.7× |
| 1 MiB prose, 128 related sources | 122.27 ms | 8.64 ms | 14.2× |
| 1 MiB source with near misses, 128 related sources | 171.93 ms | 15.64 ms | 11.0× |

The baseline argument is a single slice unless specified. For 1 MiB in 4 KiB reads the mixed scan fell from 1,289 to 89 Go allocations per field, about 49,573 to 3,488 bytes. The single-slice case stayed at 89. This metric excludes WASM linear memory and runtime startup.

Mixed uses two fixed ID patterns, Luhn validation, a proximity pair, a 48-byte source index and a 12-token rename window. The larger policy uses 128 related Python functions, a 64-byte index and 24 tokens. The near misses include a changed numeric literal, a malformed ID and a card-shaped number with an invalid checksum. A different corpus can share fewer fixed tokens. A candidate-heavy block may require all the original work plus the prefilter. For example, rules alone on prose improved only from 6.33 to 5.51 ms. Replay your own traffic before setting deadlines.

## End-to-end field scan under load

Each cell shows baseline → optimized. [Process samples](results/embedding/load.json) use independent, warmed processes for each arm. The same mixed policy reads 1 MiB in 4 KiB chunks. The drivers keep one outstanding field per worker and record up to 16,384 samples per worker over three seconds. Native Rust inspects the supplied chunks directly. Go coalesces them inside the optimized WASM binding. The measurements exclude policy startup, gateway parsing, serialization and network overhead.

| Input | Host | Workers | Fields/s | p95 ms | CPU ms/field | Sampled peak RSS MiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Log | Rust | 1 | 101 → 3,518 | 10.30 → 0.30 | 9.95 → 0.28 | 5.0 → 5.1 |
| Log | Rust | 4 | 358 → 13,333 | 11.34 → 0.31 | 11.15 → 0.30 | 5.1 → 5.7 |
| Log | Go/WASM | 1 | 9.2 → 296 | 111.00 → 3.44 | 111.69 → 3.52 | 40.5 → 43.1 |
| Log | Go/WASM | 4 | 35.9 → 1,165 | 118.07 → 3.85 | 110.29 → 3.44 | 49.2 → 43.8 |
| Near misses | Rust | 1 | 109 → 845 | 9.63 → 1.22 | 9.17 → 1.18 | 5.1 → 4.8 |
| Near misses | Rust | 4 | 389 → 3,152 | 10.73 → 1.31 | 10.26 → 1.27 | 5.4 → 5.2 |
| Near misses | Go/WASM | 1 | 6.4 → 62.9 | 157.90 → 16.40 | 159.73 → 16.08 | 40.1 → 40.4 |
| Near misses | Go/WASM | 4 | 24.2 → 233 | 169.80 → 19.61 | 162.82 → 17.13 | 48.9 → 49.9 |

These are short runs on repeated, cache-friendly fixtures. The slowest baseline had only 20 completed scans, so treat its tail estimates as directional. [The sampler](native.py) reads process CPU counters and samples RSS every 10 ms. Peak RSS includes the runtime and the test driver. It varies across processes and rose in some cases. Fewer Go allocations per field do not guarantee lower RSS. Compare before and after within a host. The Go process includes the test binary and WASM engine.

## Reproduce

From a checkout with Git history, install the prerequisites in the [Go and WASM guide](../docs/go-wasm.md) and `benchmarks/requirements.txt` in your Python environment. Run on an otherwise idle machine.

```sh
PYTHON=/path/to/venv/bin/python ./scripts/bench-embedding.sh
```

The script extracts the baseline and tracked working sources under `dist/`. It builds both with the same [Go measurement driver](../bindings/go/profile_test.go) and [Rust load driver](../examples/load.rs). The baseline uses its original scalar build settings. Set `BASELINE` to a compatible earlier revision to change that comparison. The final path contains `before.txt`, `after.txt` and `load.json`. CI repeats the Go microbenchmarks on shared runners as an informational check. Verdict failures fail CI.
