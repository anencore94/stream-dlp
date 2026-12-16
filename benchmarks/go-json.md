# Go Chat JSON inspection

A coding agent sends a Chat request containing a user message, JSON function arguments and a file as a tool result. Measure the time between receiving the serialized document and deciding whether the caller can dispatch it. The [Go reader](../bindings/go/internal/inspect/json_borrow.go) now borrows plain strings and numeric tokens. It decodes escapes into storage local to that document. A nested object gets its own decoder so it cannot overwrite its parent's token.

## Reproduce the comparison

Build on a [supported native Go host](../docs/go-native.md#build-from-source) with the Rust WASM target and Python with `psutil`. Run the following from a checkout with the history for `0418687` available.

```sh
./scripts/check-go-native.sh
./scripts/check-go-wasm.sh
PYTHON=python3 ./scripts/bench-go-json.sh
```

The [driver](../scripts/bench-go-json.sh) builds two executables with the same Rust archive, SIMD WASM module, Go engine and [benchmark code](../bindings/go/profile_test.go). The baseline uses only the original `json.go` from `0418687`. The candidate uses the working tree's JSON reader. The output directory includes four Go logs and [load measurements](results/go-json/load.json). The recorded candidate revision is the working tree on top of that baseline. Timings exclude policy compilation, construction of SDK objects, marshaling, network and model inference.

These results come from a single Apple M2 with macOS arm64, Go 1.27.4 and Rust 1.100.0. The standard Go 1.27.4 build used `encoding/json/jsontext`. Older Go toolchains and `GOEXPERIMENT=nojsonv2` use the compatibility decoder. Check your own adapter and traffic distribution before choosing a backend.

## Time and Go heap allocations per document

Each cell is the median of three benchmark means with a 300 ms target per run. The driver alternates the order of the two builds. Sizes describe the decoded tool result. A late denial replaces the final 11 bytes with a synthetic identifier. The escaped workload replaces every eighth byte with a newline encoded as `\n`. Each iteration asserts the expected decision.

<!-- go-inspect -->
| Backend | Tool result | Before ms | After ms | Speedup | Go bytes before | Go bytes after |
| --- | --- | --- | --- | --- | --- | --- |
| native | 1 KiB allowed | 0.01756 | 0.01283 | 1.37× | 10,578 | 2,296 |
| native | 1 KiB late denial | 0.02504 | 0.01516 | 1.65× | 9,586 | 2,328 |
| native | 1 KiB escaped | 0.02808 | 0.01451 | 1.94× | 11,858 | 3,576 |
| native | 64 KiB allowed | 0.14441 | 0.05212 | 2.77× | 462,265 | 2,296 |
| native | 64 KiB late denial | 0.14761 | 0.05146 | 2.87× | 396,744 | 2,328 |
| native | 64 KiB escaped | 0.28024 | 0.16597 | 1.69× | 544,201 | 84,233 |
| native | 1 MiB allowed | 1.80479 | 0.68407 | 2.64× | 7,344,254 | 2,297 |
| native | 1 MiB late denial | 1.64558 | 0.66657 | 2.47× | 6,295,683 | 2,329 |
| native | 1 MiB escaped | 3.16419 | 2.53591 | 1.25× | 8,532,134 | 1,190,399 |
| wasm | 1 KiB allowed | 0.06459 | 0.06162 | 1.05× | 22,347 | 14,121 |
| wasm | 1 KiB late denial | 0.07288 | 0.06819 | 1.07× | 22,118 | 14,876 |
| wasm | 1 KiB escaped | 0.07118 | 0.07319 | 0.97× | 23,621 | 15,368 |
| wasm | 64 KiB allowed | 0.40922 | 0.31163 | 1.31× | 474,000 | 14,075 |
| wasm | 64 KiB late denial | 0.38761 | 0.33727 | 1.15× | 409,249 | 14,877 |
| wasm | 64 KiB escaped | 0.45189 | 0.44309 | 1.02× | 555,932 | 96,011 |
| wasm | 1 MiB allowed | 5.36532 | 4.82732 | 1.11× | 7,358,850 | 16,969 |
| wasm | 1 MiB late denial | 5.26858 | 4.51368 | 1.17× | 6,310,897 | 17,764 |
| wasm | 1 MiB escaped | 6.55816 | 6.42576 | 1.02× | 8,546,559 | 1,204,910 |
<!-- /go-inspect -->

For a plain 1 MiB result, native Go allocations dropped from 155 to 70 per operation. Escaped results still need a decoded buffer. The 1 KiB escaped WASM sample was about 3% slower. Three short runs cannot establish a reliable difference at that scale. These counters exclude Rust allocation and guest memory. Raw data are available for [native before](results/go-json/native-before.txt), [native after](results/go-json/native-after.txt), [WASM before](results/go-json/wasm-before.txt) and [WASM after](results/go-json/wasm-after.txt).

## Sustained allowed requests

The [load driver](go_json.py) repeatedly checks the same prebuilt Chat document with a 1 MiB plain result for three seconds per warmed process. One closed-loop client runs per worker. The [sampler](native.py) includes process CPU across threads and samples RSS about every 10 ms. Short memory peaks may be missed. These are cache-friendly inspections per second, with no provider traffic.

<!-- go-json-load -->
| Backend | Workers | Version | Docs/s | p50 ms | p95 ms | p99 ms | CPU ms/doc | Peak RSS MiB |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| native | 1 | before | 558 | 1.726 | 2.176 | 3.003 | 2.078 | 23.3 |
| native | 1 | after | 1,364 | 0.671 | 1.050 | 1.801 | 0.696 | 13.6 |
| native | 4 | before | 1,482 | 2.367 | 4.369 | 8.502 | 2.194 | 47.0 |
| native | 4 | after | 5,054 | 0.689 | 1.175 | 1.878 | 0.728 | 15.5 |
| wasm | 1 | before | 197 | 4.996 | 5.444 | 7.184 | 5.579 | 43.7 |
| wasm | 1 | after | 244 | 4.041 | 4.375 | 4.864 | 4.305 | 45.3 |
| wasm | 4 | before | 687 | 5.405 | 8.375 | 11.719 | 5.508 | 81.0 |
| wasm | 4 | after | 941 | 4.132 | 4.873 | 5.599 | 4.201 | 48.2 |
<!-- /go-json-load -->

## Correctness checks

[Storage tests](../bindings/go/internal/inspect/json_borrow_test.go) check actual slice addresses for an unescaped 1 MiB string and a number. [Scenario tests](../bindings/go/json_test.go) exercise decoded duplicate keys, escaped identifiers, surrogate handling, cancellation, input reuse and size limits. The differential fuzz target compares both decoders through the shared policy walker. The recorded local 30-second run completed 309,361 executions without a mismatch. CI replays the seeds and runs the compatibility build. Shared-runner timings are informational.

To repeat fuzzing after the native build, run from `bindings/go`.

```sh
GOWORK=off GOTOOLCHAIN=go1.27.4 CGO_ENABLED=1 STREAMREDACT_TEST_BACKEND=native \
  go test -tags streamredact_native -mod=readonly -run '^$' -fuzz '^FuzzInspectJSON$' -fuzztime=30s -parallel=3 .
```
