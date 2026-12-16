# Local agent and output guard measurements

These measurements cover the scanner and ASGI service on one Apple Silicon Mac with Python 3.12.11. There is no model, network, browser or terminal delay. Timing in CI is informational. Decision parity and denial checks must pass.

## First output under a complete-response hold

[Driver](stream_output.py) · [0.2.0.dev5 baseline](results/agent-runtime/dev5.json) · [0.2.0.dev6](results/agent-runtime/dev6.json)

The current [CI check](stream_output.py) gives each streaming client a slot and reserves one additional request slot for ordinary traffic. All eight concurrent streams must finish without capacity errors. The gateway defaults are unchanged.

Each row uses a fresh process per version, one clean warm-up and 64 clean requests in fixed-size concurrent groups. The scripted transport yields 128 SSE data events per reply with an event-loop yield between events. The 32 KiB case uses 256-byte deltas and the 1 MiB case uses 8 KiB deltas. All guarded cells first reject a synthetic identifier split across the last two deltas. The checker aborts on leaked success headers or content. One ASCII regex is enabled. The client counts markers and checks completion.

| Text | Clients | First body p95 ms, old → new | Complete p95 ms, old → new | Requests/s, old → new | CPU ms/request, old → new | Peak RSS MiB, old → new |
|---|---:|---:|---:|---:|---:|---:|
| 32 KiB | 1 | 2.87 → 2.50 | 2.96 → 2.61 | 373 → 408 | 1.21 → 1.01 | 40.8 → 41.1 |
| 32 KiB | 8 | 9.69 → 7.56 | 10.25 → 7.89 | 862 → 1,077 | 0.97 → 0.74 | 41.3 → 41.7 |
| 1 MiB | 1 | 7.09 → 4.23 | 7.37 → 4.48 | 146 → 240 | 5.33 → 2.67 | 47.6 → 46.4 |
| 1 MiB | 8 | 40.92 → 22.15 | 41.96 → 23.75 | 195 → 368 | 4.95 → 2.50 | 55.9 → 56.1 |

The new version reuses one strict decoder per response, recognizes single LF-framed events directly, releases the delta list after assembly and encodes the verified envelope with orjson. The RSS high-water mark includes the interpreter, allocations and warm-up. There is no consistent memory reduction. The no-inspection control in the new build delivered a first body at 0.55 ms p95 for 1 MiB with eight clients. The guarded profile still waits for the **entire generation**. A real client's first token will also reflect that wait. Measurements are single-host samples and the two releases were run sequentially.

## Incremental turns versus replay

[Driver](session_history.py) · [Raw results](results/agent-runtime/history.json) · [Full-replay parity test](../tests/turns.rs)

A Python caller feeds a native Rust scanner 4 KiB per turn. Only the final pair completes a synthetic identifier. Both paths check the current field independently and also compare the joined history. One replays all accepted fields. The other checks the current field and the retained boundary. Median total wall time for a complete session over seven trials after one warm-up follows.

| Turns | Full replay ms | Incremental ms | Prior payload bytes, replay → incremental |
|---:|---:|---:|---:|
| 8 | 0.0310 | 0.0062 | 28,672 → 12 |
| 64 | 1.1766 | 0.0479 | 258,048 → 12 |
| 256 | 17.3789 | 0.1914 | 1,044,480 → 12 |

Payload bytes count logical history. Repeated synthetic buffers can share physical storage. This test excludes host-side hashing, locking, session IDs, rule compilation, network traffic and any LLM inference. A different rule width changes retained bytes. The stateless Chat route still reads the full submitted transcript.

## Reproduce

Use the same interpreter for both builds and run on an idle machine. The baseline is [4e26b92](https://github.com/anencore94/streamredact/commit/4e26b92244844db7b492223d8ba2dd004ac47dc7). From the current checkout in a disposable virtual environment, run the following on macOS or Linux.

```sh
set -eu
base=$(mktemp -d)
git archive 4e26b92 | tar -x -C "$base"
python -m pip install --config-settings=maturin.build-args=--locked "$base/bindings/python[gateway]"
python -I benchmarks/stream_output.py --requests 64 > before.json
python -m pip install --config-settings=maturin.build-args=--locked './bindings/python[gateway]'
python -I benchmarks/stream_output.py --requests 64 > after.json
python -I benchmarks/session_history.py > turns.json
```

The recorded runs used HTTPX 0.29.0 and orjson 3.13.0 for the new encoder. Compare equivalent sizes, clients and guard settings. Inspect the first-body, completion and CPU distributions separately before deciding on a user-facing latency budget.
