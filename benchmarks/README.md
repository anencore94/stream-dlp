# Reproduce the Stream DLP benchmarks

Run the commands below from the repository root. The checked-in results describe synthetic fixtures on one host. See the [results and host configuration](results/README.md).

## Reproduce

Use Rust stable with Edition 2024 support and a Python environment with the target LiteLLM checkout's proxy dependencies and its own native extension built.

```sh
cargo test --locked --release
cargo run --locked --release --example bench
cargo build --locked --release -p stream-dlp-python
ln -sf target/release/libstream_dlp_native.dylib stream_dlp_native.abi3.so
PYTHONPATH="$PWD:/path/to/litellm" python integration/verify.py --live
```

On Linux, use `target/release/libstream_dlp_native.so` as the symlink target. The live harness binds to loopback and generates a transient proxy key. Its mock provider receives synthetic test data only. The measurements are nanoseconds per request or scan. The HTTP benchmark runs separate proxy processes with the policy off and on, so it describes observed round trips and does not isolate marginal hook overhead.

## Repeatable load tests

Build release artifacts as above, then install the pinned sampler and build the Rust load driver.

```sh
python -m pip install -r benchmarks/requirements.txt
cargo build --locked --release --example load
PYTHONPATH="$PWD" python benchmarks/load.py > local.jsonl
PYTHONPATH="$PWD:/path/to/litellm" python benchmarks/load.py \
  --modes http-off http-on > http.jsonl
python benchmarks/compare.py local.jsonl
python benchmarks/compare.py new-local.jsonl --baseline local.jsonl --max-regression-pct 15
```

The full matrix changes one dimension from a 64 KiB, two-rule, single-client baseline. It covers 1 KiB to 1 MiB, 2 to 64 total rules, sparse and dense near-miss candidates, 12- and 48-byte proximity windows, and 1, 4 or 16 concurrent clients. `--quick` trims the matrix for a smoke run. Defaults are three independent repeats with two measured seconds each. Run on the same machine with comparable background load and release builds before using a regression threshold.

Each JSONL sample records successful operations per second, p50/p95/p99, process CPU seconds, average CPU cores, CPU microseconds per operation, idle RSS and RSS sampled approximately every 10 ms. Latency quantiles use up to the last 16,384 operations per client. Throughput counts all completed operations. Clients issue one operation at a time, so the result measures closed-loop capacity. There is no independent arrival-rate queue.

Rust and PyO3 pass identical 1 KiB chunks. Local CPU and RSS include the in-process driver and timing storage. HTTP sends a single parsed chat field through a fresh single-worker LiteLLM proxy to a loopback mock, with preflight checks that verify guardrail behavior. HTTP latency includes both hops, and process CPU/RSS count only the proxy. Peak RSS is sampled, and an HTTP on/off difference includes process-level variability. Tests use synthetic nonmatching inputs for timed full scans.

## Isolate the guardrail cost

```sh
cargo run --locked --release --example compare_scan -- 8 75 > core-ab.csv
PYTHONPATH="$PWD:/path/to/litellm" python benchmarks/hook_ab.py > hook-ab.jsonl
cargo build --locked --release --example load
PYTHONPATH="$PWD" python benchmarks/load.py --seconds 1 --repeat 3 \
  --modes rust-reference rust pyo3-reference pyo3 > load-ab.jsonl
```

The scanner uses one compiled multi-pattern search per window for policies that fit the
combined compilation budget. If the combined matcher cannot compile within that budget,
it uses the original per-rule search. Rule priority and match byte offsets follow the same policy semantics. To reproduce the original per-rule backend explicitly, use
`Policy::compile_reference` in Rust or `Scanner(..., reference=True)` in Python.

The direct benchmark alternates reference and optimized executions on the same fixtures,
matching hit offsets before timing. The live benchmark runs a randomized no-op, reference
and optimized hook in one LiteLLM worker with one model and one local mock provider.
It measures the hook body on the server, both wall and thread CPU time, and separately
measures the Python call into the Rust binding. Subtracting the matched no-op arm estimates
incremental policy work inside the callback. The timer excludes dispatcher overhead.
The extra timer around each binding call is benchmark instrumentation. HTTP round trip
includes the rest of the proxy, network and mock provider and is reported independently.

The load matrix compares reference and optimized backends in both direct Rust and PyO3
modes. CPU and RSS refer to the named process and include benchmark machinery. Run these
three experiments sequentially on the same machine to avoid competing for CPU.

To vary only the rule count in the live benchmark, use
`python benchmarks/hook_ab.py --rule-count-sweep --rounds 100 --warmup 15` with the same
`PYTHONPATH` as above. It keeps the input at 64 KiB and grows the two rule types together.
