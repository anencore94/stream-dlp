# A private check at the gateway

A team wants to mask a label and veto a restricted prompt before dispatch. On an ordinary request the custom hooks should preserve the content. When a replacement creates a DLP match or the private check vetoes a request, the upstream transport must receive zero calls and zero bytes.

## Reproduce

From the repository root, create a Python 3.12 environment with Rust available. Install the gateway and example extension in the same environment.

```sh
python -m pip install --config-settings=maturin.build-args=--locked './bindings/python[gateway]'
python -m pip install --config-settings=maturin.build-args=--locked ./examples/private-policy
python -I benchmarks/test_native_hooks.py
python -I benchmarks/native_hooks.py --requests 128 > native-hooks.json
```

The [scenario tests](test_native_hooks.py) check the exact forwarded bytes and both denial paths. [The benchmark](native_hooks.py) uses the [same built-in policy](../integration/gateway-policy.json) in all three arms. The example is synthetic and sends nothing over the network.

## What is measured

A single serial client supplies a ready, compact UTF-8 Chat Completions request in one ASGI event. The filler repeats an ASCII sentence about inspecting a Python API. This includes uppercase I and P candidates that the Rust scanner needs to check. The only user message ends in ordinary text or `PRIVATE_LABEL`. Each request is measured with the same three configurations, shuffled each round with a fixed seed.

| Configuration | Clean input | Input with the label |
|---|---|---|
| Built-in policy alone | Original bytes | Original bytes including the label |
| Python `rewrite` and `allow_if` | Same JSON content | `[removed]` in the decoded message |
| Separately installed Rust `native_hook` | Original bytes | `[removed]` in the raw JSON bytes |

The baseline measures the cost of the gateway without a private rule. Only the two custom configurations perform the same task on these inputs. The harness checks the exact outgoing bytes after **every** timed exchange. Each size also has a built-in DLP probe and two custom probes. One rewrite introduces `DEMO-123456`, which must produce 400. The other probe contains `DENY_NATIVE`, which must produce 403. The harness fails if even an empty request reaches the mock transport on a denial.

- **Admission latency** starts at ASGI entry and ends at the first mock HTTPX transport call. It includes authentication, request parsing, configured callbacks, built-in DLP and HTTP request construction.
- **CPU and throughput** use process CPU time and elapsed time for the entire local exchange, including a fixed mock JSON response. They exclude sending data over a network, model inference and output verification.
- **Private callback time** measures the rewrite and veto pair directly against a prepared Python dictionary or prepared bytes. This includes the Python-to-Rust calls and any replacement allocation. It omits gateway work, JSON parsing, serialization and the built-in policy. Treat it as a separate measurement, never as a component to subtract from the ASGI median.

The Python example inspects one decoded message. The Rust example searches the entire raw JSON body for literal ASCII markers. These rules agree on the controlled payloads. Escapes, multiple fields and arbitrary JSON may give different results. A production policy needing semantic equivalence must inspect decoded content. The fixture is unsuitable as a general redactor.

## Observed costs

[Saved measurements](results/native-hooks.json) from macOS arm64, Python 3.12.11, StreamRedact 0.2.0.dev4, private-policy 0.1.0 and HTTPX 0.29.0. Each configuration had eight warmups and 128 timed samples per size and workload. Every denial added zero transport calls and bytes. The test fixes the input and randomization seed. Timing varies with the machine and other work.

| KiB | Input | Configuration | Admission p50 µs | Admission p95 µs | CPU µs / exchange | Exchanges / s | Private pair p50 µs |
|---:|---|---|---:|---:|---:|---:|---:|
| 4 | Clean | Built-in alone | 66.2 | 92.2 | 93.2 | 6,214 | — |
| 4 | Clean | Python | 91.3 | 133.2 | 123.2 | 5,211 | 3.9 |
| 4 | Clean | Rust | 69.2 | 88.2 | 95.9 | 6,120 | 2.0 |
| 4 | Mask | Built-in alone | 56.8 | 74.5 | 81.4 | 6,805 | — |
| 4 | Mask | Python | 81.8 | 105.0 | 108.4 | 5,726 | 5.4 |
| 4 | Mask | Rust | 68.3 | 87.1 | 92.0 | 6,344 | 2.4 |
| 64 | Clean | Built-in alone | 126.0 | 231.5 | 163.3 | 4,140 | — |
| 64 | Clean | Python | 425.3 | 503.7 | 463.5 | 1,856 | 62.5 |
| 64 | Clean | Rust | 159.0 | 202.1 | 194.4 | 3,760 | 32.1 |
| 64 | Mask | Built-in alone | 125.1 | 182.2 | 158.3 | 4,418 | — |
| 64 | Mask | Python | 458.9 | 596.5 | 502.6 | 1,737 | 81.8 |
| 64 | Mask | Rust | 224.4 | 298.5 | 260.8 | 3,046 | 36.0 |
| 1,024 | Clean | Built-in alone | 1,113.5 | 1,457.7 | 1,196.0 | 774 | — |
| 1,024 | Clean | Python | 5,633.4 | 7,383.4 | 5,766.6 | 169 | 940.8 |
| 1,024 | Clean | Rust | 1,642.8 | 2,300.3 | 1,739.5 | 544 | 481.0 |
| 1,024 | Mask | Built-in alone | 1,060.6 | 1,150.9 | 1,104.2 | 854 | — |
| 1,024 | Mask | Python | 5,739.5 | 6,076.4 | 5,800.1 | 170 | 1,235.1 |
| 1,024 | Mask | Rust | 2,473.2 | 2,667.8 | 2,523.5 | 386 | 525.7 |

For 1 MiB clean requests, median admission was 5.63 ms with Python and 1.64 ms with the Rust extension. With a label to replace, admission was 5.74 ms and 2.47 ms respectively. The isolated callback pair also took less time in Rust. The gateway accounts for part of the difference. A Python rewrite always returns a dict, which the gateway serializes and reparses. The Rust rewrite can return `None` when nothing changed and return final bytes directly when a replacement is needed. The gateway still validates the replacement and inspects it before release.

The baseline remains useful when no custom transform is required. Its 1 MiB clean median was 1.11 ms. The Rust extension added about 0.53 ms to that path in this run. These results do not estimate the cost of a JSON-aware Rust redactor, asynchronous authorization, traffic under concurrent load or a provider round trip.
