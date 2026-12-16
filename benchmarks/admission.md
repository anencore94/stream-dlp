# Cost before the first upstream call

An agent uploads a mostly clean history. An allowed request must reach the intended transport unchanged. A match at the end must never reach it. To isolate how long the front proxy adds before forwarding, [admission.py](admission.py) supplies ready ASGI events and stops the latency clock on entry to a mock HTTPX transport. This includes authentication, JSON, schema and policy checks, task scheduling and request construction. It excludes network time, model inference and custom hooks.

## Reproduce

Use separate virtual environments for the [dev2 baseline](https://github.com/anencore94/streamredact/commit/407db4360c1c5994b10da4bc397a0905a61bd005) and the dev3 checkout. Install each checkout's `bindings/python[gateway]` with Rust available or use the matching candidate wheel. Use the **same dev3 harness** with each installed package.

```sh
python -m pip install './bindings/python[gateway]' 'httpx==0.29.0' -r benchmarks/requirements.txt
python -I benchmarks/admission.py --requests 128 > admission.json
python -I benchmarks/gateway.py --requests 256 > loopback.json
```

## Results

macOS arm64, Python 3.12.11, HTTPX 0.29.0, one serial client, eight warmups and 128 allowed samples per cell. A [single policy](../integration/gateway-policy.json) checks a padded Chat Completions user message. Each pair below reads **dev2 → dev3**. See [baseline](results/admission-dev2.json) and [candidate](results/admission-dev3.json) for throughput, environment and byte counts. Each denial added zero transport calls.

| Body | ASGI chunk | p50 µs | p95 µs | CPU µs / exchange | Python peak MiB |
|---|---|---:|---:|---:|---:|
| 4 KiB | 4 KiB | 72.1 → 58.6 | 97.2 → 82.3 | 102.7 → 89.3 | 0.022 → 0.016 |
| 64 KiB | 64 KiB | 141.6 → 123.0 | 172.3 → 163.2 | 175.8 → 157.7 | 0.197 → 0.133 |
| 64 KiB | 16 KiB | 144.3 → 131.3 | 181.4 → 166.0 | 178.4 → 166.8 | 0.198 → 0.196 |
| 1024 KiB | 1024 KiB | 1158.8 → 1127.9 | 1278.1 → 1204.9 | 1233.4 → 1167.3 | 3.010 → 2.008 |
| 1024 KiB | 16 KiB | 1299.6 → 1224.0 | 1413.6 → 1481.0 | 1371.5 → 1335.8 | 3.025 → 3.008 |
| 2048 KiB | 2048 KiB | 8141.1 → 2314.3 | 14014.5 → 2504.2 | 5523.6 → 2360.0 | 4.018 → 4.008 |
| 2048 KiB | 16 KiB | 8709.4 → 2768.5 | 10696.4 → 2911.4 | 6438.5 → 2865.6 | 4.024 → 6.008 |

The dedicated proxy previously spooled and replayed requests before joining them again. Above 1 MiB it used disk workers. It now reuses single-event bytes and accumulates fragmented uploads under a hard limit. For a 2 MiB request in 16 KiB chunks, p50 fell 68% and traced peak memory rose about 49%. A 1 MiB fragmented request showed a higher p95 and lower throughput in this run. Choose limits for the actual concurrency and expansion of decoded JSON.

CPU and throughput cover the entire mock exchange. Peak is the maximum traced Python allocation in a separate warmed exchange. It excludes prebuilt events, native allocations, disk cache and other process memory. The two builds ran sequentially on one host. These are descriptive measurements, with no statistical confidence claim.

The [separate loopback HTTP run](results/gateway-dev3.json) compares a direct mock with the proxy at one and eight clients. At one client, p50 was 0.637 → 1.213 ms for 4 KiB and 0.689 → 1.469 ms for 64 KiB. The extra hop remains significant. Small changes in these HTTP timings relative to the [earlier run](results/gateway.json) do not establish a speedup. All four blocked probes added zero mock requests and bytes.
