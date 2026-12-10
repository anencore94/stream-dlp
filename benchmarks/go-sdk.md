# Bifrost and kagent SDK inspection

A Go coding agent sends a transcript with a user request, a file-reader call and a tool result. The [direct adapters](../docs/go-sdk.md) inspect the supported SDK objects before dispatch. This comparison times validation plus the DLP decision on the **same prebuilt SDK request**. The JSON control uses `json.Marshal` and `InspectJSON`. The direct arm reads the fields, including the keys, without building a second request body. Both arms use the current validation logic and mixed policy. The benchmark fails if a direct case would use the compatibility path or an unexpected decision is returned.

## Reproduce

Use the [Go native build prerequisites](../docs/go-native.md#build-from-source), the Rust WASM target and Python with `psutil`. Run at the repository root.

```sh
./scripts/check-go-native.sh
./scripts/check-go-wasm.sh
PYTHON=python3 ./scripts/bench-go-sdk.sh
python3 -I benchmarks/scorecard.py --check
```

The [driver](../scripts/bench-go-sdk.sh) prints a unique directory under `dist/`. The last command verifies the checked-in reports. To regenerate these tables from a new run, review the four text logs and `load.json`, copy those five files into `benchmarks/results/go-sdk/` and use `python3 -I benchmarks/scorecard.py --write`. Keep the fixtures and software versions with the results.

These measurements used an Apple M2, macOS arm64, Go 1.27.4 and Rust 1.100.0. The recorded revision is the working tree on top of `39e01c0` with direct inspection enabled. Each SDK has a different request schema. Compare paths within an SDK. Neither arm includes request construction, final provider serialization, HTTP, inference or tool execution. The SDK input is immutable and repeatedly reused. Cache locality can inflate throughput.

## Per-request cost

Median of three Go benchmark means per case, targeting 200 ms each. Result sizes are decoded byte counts. Plain logs repeat `Logs OK.`. Escaped results replace every eighth byte with a newline. Denials use a long run of `x` and a final 11-byte identifier, so differences between allowed and denied workloads also reflect the input distribution. The Go heap counters exclude Rust and WASM guest allocations.

<!-- sdk-timing -->
| SDK | Backend | Result | JSON ms | Direct ms | Speedup | JSON B/op | Direct B/op |
| --- | --- | --- | --- | --- | --- | --- | --- |
| bifrost | native | 1 KiB | 0.0323 | 0.0214 | 1.51× | 10,384 | 3,993 |
| bifrost | native | 64 KiB | 0.1549 | 0.0292 | 5.32× | 336,294 | 3,993 |
| bifrost | native | 1 MiB | 2.0232 | 0.1547 | 13.08× | 6,029,092 | 3,993 |
| bifrost | native | 1 MiB escaped | 5.7905 | 0.1663 | 34.82× | 10,315,050 | 3,993 |
| bifrost | native | 1 MiB deny | 4.7656 | 2.9203 | 1.63× | 6,023,841 | 3,642 |
| bifrost | wasm | 1 KiB | 0.1098 | 0.0980 | 1.12× | 32,251 | 25,278 |
| bifrost | wasm | 64 KiB | 0.4375 | 0.2936 | 1.49× | 334,292 | 25,279 |
| bifrost | wasm | 1 MiB | 5.4560 | 3.8883 | 1.40× | 6,014,112 | 28,170 |
| bifrost | wasm | 1 MiB escaped | 10.2161 | 3.8810 | 2.63× | 10,683,664 | 28,178 |
| bifrost | wasm | 1 MiB deny | 43.2369 | 40.0933 | 1.08× | 6,132,995 | 24,809 |
| kagent | native | 1 KiB | 0.0215 | 0.0146 | 1.47× | 4,052 | 3,176 |
| kagent | native | 64 KiB | 0.0995 | 0.0216 | 4.60× | 77,796 | 3,176 |
| kagent | native | 1 MiB | 1.2922 | 0.1489 | 8.68× | 1,243,590 | 3,176 |
| kagent | native | 1 MiB escaped | 3.4460 | 0.1626 | 21.20× | 3,161,318 | 3,176 |
| kagent | native | 1 MiB deny | 4.0455 | 2.9072 | 1.39× | 1,267,267 | 3,040 |
| kagent | wasm | 1 KiB | 0.0827 | 0.0781 | 1.06× | 21,470 | 20,537 |
| kagent | wasm | 64 KiB | 0.3744 | 0.2923 | 1.28× | 94,836 | 20,536 |
| kagent | wasm | 1 MiB | 4.6985 | 3.5456 | 1.33× | 1,187,751 | 23,416 |
| kagent | wasm | 1 MiB escaped | 7.0935 | 3.7377 | 1.90× | 2,977,050 | 23,421 |
| kagent | wasm | 1 MiB deny | 41.6200 | 40.6504 | 1.02× | 1,290,385 | 22,368 |
<!-- /sdk-timing -->

The [Bifrost fixture](../bindings/go/bifrost/fields_test.go) includes fallback metadata and JSON function arguments. The [kagent fixture](../bindings/go/kagent/fields_test.go) uses string maps for arguments and the tool response. See [Bifrost native](results/go-sdk/bifrost-native.txt), [Bifrost WASM](results/go-sdk/bifrost-wasm.txt), [kagent native](results/go-sdk/kagent-native.txt) and [kagent WASM](results/go-sdk/kagent-wasm.txt).

## Concurrent allowed requests

The [load driver](go_sdk.py) starts a fresh warmed process per case. Each caller repeatedly checks the same 1 MiB allowed result for three seconds. One caller runs per worker. The [shared driver](../bindings/go/internal/loadtest/load.go) records up to 16,384 final latency samples per worker and counts all operations. CPU is total process CPU time per check. The [sampler](native.py) reads process RSS about every 10 ms and can miss short peaks. [Raw observations](results/go-sdk/load.json) include operation counts, sample counts and idle RSS.

<!-- sdk-load -->
| SDK | Host | Workers | Path | Checks/s | p50 ms | p95 ms | p99 ms | CPU ms | RSS MiB |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| bifrost | native | 1 | json | 497 | 1.962 | 2.176 | 2.702 | 2.668 | 42.8 |
| bifrost | native | 1 | direct | 6,292 | 0.152 | 0.176 | 0.198 | 0.160 | 30.0 |
| bifrost | native | 4 | json | 1,487 | 2.602 | 3.425 | 4.260 | 2.383 | 119.1 |
| bifrost | native | 4 | direct | 22,198 | 0.175 | 0.200 | 0.228 | 0.180 | 32.5 |
| bifrost | wasm | 1 | json | 186 | 5.302 | 5.546 | 6.536 | 5.990 | 60.3 |
| bifrost | wasm | 1 | direct | 277 | 3.545 | 3.755 | 4.712 | 3.820 | 66.5 |
| bifrost | wasm | 4 | json | 691 | 5.714 | 6.233 | 6.889 | 5.635 | 99.1 |
| bifrost | wasm | 4 | direct | 1,115 | 3.491 | 3.968 | 4.705 | 3.572 | 69.2 |
| kagent | native | 1 | json | 767 | 1.264 | 1.413 | 1.587 | 1.395 | 32.5 |
| kagent | native | 1 | direct | 5,694 | 0.156 | 0.222 | 0.467 | 0.165 | 23.6 |
| kagent | native | 4 | json | 2,672 | 1.390 | 1.706 | 2.667 | 1.423 | 52.9 |
| kagent | native | 4 | direct | 23,700 | 0.162 | 0.182 | 0.246 | 0.169 | 26.6 |
| kagent | wasm | 1 | json | 201 | 4.721 | 5.701 | 9.379 | 5.168 | 52.8 |
| kagent | wasm | 1 | direct | 281 | 3.531 | 3.685 | 3.948 | 3.780 | 54.8 |
| kagent | wasm | 4 | json | 825 | 4.707 | 5.395 | 6.271 | 4.806 | 78.8 |
| kagent | wasm | 4 | direct | 1,113 | 3.458 | 4.122 | 5.568 | 3.555 | 59.5 |
<!-- /sdk-load -->

These numbers apply to requests eligible for direct inspection. The fallback still pays for JSON serialization. A single WASM worker used more sampled peak RSS on the direct path in both SDKs. Repeat the load run with representative input and concurrency before sizing a deployment.
