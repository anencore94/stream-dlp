# StreamRedact benchmark scorecard

Use the row that corresponds to the deployment boundary. Each section comes from its own synthetic run on macOS arm64, CPython 3.12.11 and Rust release builds. The local load driver reported eight logical CPUs. Network tests used a loopback mock provider. These are historical fixtures. The data here make no speed comparison across gateways.

Go agents can also [compare Chat JSON readers](go-json.md) on native Rust and WASM. For checks starting from a typed SDK request, see the [Bifrost and kagent measurements](go-sdk.md). CI verifies both reports against their raw results.

## What does a separate HTTP sidecar add?

[Raw request timings and mock delivery counts](results/gateway.json) · [Reproduce](README.md#measure-the-standalone-gateway-hop)

One `create_gateway` process in front of a fixed mock Chat Completions endpoint, compared with the same endpoint directly. Each cell contains 256 clean requests per arm over reused HTTP/1.1 connections. The policy checks one bounded regex and one keyword pair. All four blocked controls returned HTTP 400 and added zero mock requests and zero body bytes.

<!-- gateway -->
| KiB | Clients | Path | p50 ms | p95 ms | p99 ms | Req/s | CPU µs/req | RSS MiB |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 | 1 | direct | 0.606 | 0.677 | 0.716 | 1,508 | — | — |
| 4 | 1 | guarded | 1.141 | 1.229 | 1.327 | 833 | 593 | 49.69 |
| 4 | 8 | direct | 7.007 | 9.100 | 9.211 | 799 | — | — |
| 4 | 8 | guarded | 7.918 | 9.659 | 9.795 | 733 | 653 | 49.97 |
| 64 | 1 | direct | 0.655 | 0.699 | 0.763 | 1,420 | — | — |
| 64 | 1 | guarded | 1.448 | 1.521 | 1.590 | 668 | 759 | 50.06 |
| 64 | 8 | direct | 7.002 | 9.220 | 9.478 | 794 | — | — |
| 64 | 8 | guarded | 7.836 | 10.021 | 10.248 | 707 | 750 | 50.48 |
<!-- /gateway -->

The extra local hop increased median latency in every cell. With one 64 KiB request at a time, throughput fell by about half. These times include forwarding, JSON parsing and scheduling. Neither LiteLLM nor Bifrost was running. CPU and RSS refer only to the sidecar, sampled after waves for RSS. The p99 estimate is sensitive to a few requests. Measure your actual traffic and connection reuse before choosing an inline hook or a separate service.

## When is the combined matcher worthwhile?

[LiteLLM hook sweep](results/hook-rule-count.jsonl) · [Reproduce](README.md#isolate-the-guardrail-cost)

One [LiteLLM worker](results/README.md) at checkout `675f6ce964`, 64 KiB of clean text with no keyword candidates, a 12-byte gap and equal counts of regexes and proximity pairs. Both matchers use Rust. Each incremental time subtracts a no-op callback in the same randomized round. Savings use the paired difference between matchers. The p95 and p99 columns report raw combined callback time. All times are µs.

<!-- hooks -->
| Rules | Per-rule p50 | Combined p50 | Saved p50 | p95 | p99 | Wins |
| --- | --- | --- | --- | --- | --- | --- |
| 2 | 26.33 | 19.04 | 7.75 | 25.62 | 52.50 | 97/100 |
| 4 | 41.40 | 18.50 | 23.06 | 25.12 | 27.08 | 100/100 |
| 8 | 70.60 | 19.21 | 52.42 | 25.54 | 26.88 | 100/100 |
| 16 | 127.54 | 18.58 | 109.83 | 26.54 | 28.12 | 100/100 |
| 32 | 244.96 | 18.29 | 227.15 | 25.04 | 31.58 | 100/100 |
| 64 | 474.92 | 18.81 | 455.69 | 24.38 | 42.88 | 100/100 |
<!-- /hooks -->

The smallest tested policy already saved time. For an illustrative target of **50 µs saved per request**, eight rules were the first measured point to clear it. The sweep did not include one rule. Dense candidates and wider gaps can substantially increase cost. In a [separate run](results/README.md#hook-result), a 16-rule dense fixture at a 48-byte gap took 94.50 µs incremental median. Hook timing excludes dispatch and network I/O.

## Which runtime meets the tail latency budget?

[Local load](results/load-ab.jsonl) · [Reproduce](README.md#repeatable-load-tests)

Combined matcher, no HTTP, nonmatching 1 KiB chunks. Medians of three one-second closed-loop runs, including the driver. The p99 uses up to the last 16,384 operations per client per run. RSS is sampled whole-process peak. Times are µs per field.

<!-- load -->
| API | KiB | Rules | Clients | Ops/s | p50 | p95 | p99 | CPU | RSS MiB |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| rust | 1 | 2 | 1 | 3,822,472 | 0.21 | 0.25 | 0.29 | 0.26 | 3.73 |
| pyo3 | 1 | 2 | 1 | 1,787,356 | 0.46 | 0.46 | 0.58 | 0.56 | 25.92 |
| rust | 64 | 2 | 1 | 115,333 | 8.38 | 9.25 | 11.88 | 8.67 | 3.91 |
| pyo3 | 64 | 2 | 1 | 101,748 | 9.58 | 9.83 | 13.21 | 9.83 | 26.06 |
| rust | 1024 | 2 | 1 | 7,358 | 131.54 | 156.96 | 227.79 | 135.79 | 4.69 |
| pyo3 | 1024 | 2 | 1 | 6,860 | 143.75 | 159.38 | 176.50 | 145.84 | 28.81 |
| rust | 64 | 64 | 1 | 115,204 | 8.46 | 8.71 | 11.29 | 8.68 | 7.27 |
| pyo3 | 64 | 64 | 1 | 101,487 | 9.58 | 9.83 | 13.12 | 9.86 | 29.16 |
| rust | 64 | 2 | 4 | 399,382 | 9.54 | 10.04 | 13.04 | 9.97 | 4.84 |
| pyo3 | 64 | 2 | 4 | 318,878 | 11.08 | 21.79 | 42.54 | 11.87 | 28.27 |
| rust | 64 | 2 | 16 | 498,116 | 10.29 | 28.00 | 43.42 | 14.95 | 9.48 |
| pyo3 | 64 | 2 | 16 | 144,019 | 44.50 | 358.92 | 598.92 | 23.74 | 31.95 |
<!-- /load -->

For an illustrative 100 µs local p99 budget at 64 KiB and 16 clients, only direct Rust fit in this run. The Python driver uses threads. Its additional overhead includes scheduling and the Python loop. Throughput here counts local field scans.

## What does source-code protection add?

[File reads](results/code-excerpts.json) · [Reproduce](README.md#coding-agent-file-reads)

Python `AgentPolicy.inspect_tool_result` with one regex and one keyword pair, optionally adding a 64-byte normalized source index. Apple M2, development wheel 0.2.0.dev1, 100 clean calls per cell. All latency and CPU values are µs.

<!-- code -->
| KiB | Rules p50 | + Code p50 | + Code p95 | + Code CPU | + Code MiB/s |
| --- | --- | --- | --- | --- | --- |
| 1 | 0.79 | 4.94 | 6.54 | 5.38 | 189.73 |
| 64 | 12.06 | 274.23 | 294.04 | 276.44 | 226.50 |
| 1024 | 156.75 | 4415.10 | 4656.58 | 4406.71 | 226.27 |

The 256 references occupied 51,664 bytes. The index used 570,832 heap bytes. At width 64 the normalized matcher had 100% precision and 75% recall.
<!-- /code -->

For a 1 ms per-result budget, evaluate large reads separately. A width of 48 blocked every shared-import fixture. Width 96 missed every partial copy. Width 64 missed every renamed copy. The [96 labeled examples](results/README.md#coding-agent-file-reads) are synthetic variants, so their accuracy does not estimate production precision.

## How much does holding an upload cost?

[Loopback HTTP](results/spool-latency.json) · [Separate ASGI memory trials](results/spool-memory.json) · [Reproduce](README.md#tune-the-spool-for-concurrent-uploads)

LiteLLM 1.110.0 and StreamRedact 0.1.4.dev0, one worker, 1 MiB allowed wire body, 16 KiB chunks. Each cell uses 128 requests. The baseline runs only the parsed pre-call hook. Spool rows add ingress inspection and retain the final hook. Memory is median growth above idle across three separate processes.

<!-- uploads -->
| Clients | Path | p50 ms | p95 ms | Active req/s | Paused MiB | Peak MiB |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | baseline | 9.83 | 10.23 | 101.0 | 1.31 | 2.53 |
| 1 | spool-64k | 13.11 | 14.12 | 75.7 | 0.14 | 1.31 |
| 1 | spool-1024k | 10.39 | 10.79 | 95.7 | 0.11 | 1.34 |
| 8 | baseline | 84.00 | 91.60 | 87.9 | 10.59 | 25.33 |
| 8 | spool-64k | 101.24 | 109.66 | 73.8 | 0.86 | 20.97 |
| 8 | spool-1024k | 87.97 | 94.87 | 84.4 | 5.80 | 16.03 |
<!-- /uploads -->

At eight clients, the 1 MiB spool traded higher memory while uploads were paused for lower latency than the 64 KiB spool. It still added latency relative to pre-call alone. Compare [two later admission-limit runs](results/README.md#admission-limits-on-allowed-requests) for real variation in p95. Check [zero provider bytes on denial](../integration/test_chat_ingress.py) separately from timing.

## Verification

[Verify these tables](README.md#verify-the-benchmark-scorecard) offline. For live regression checks, [compare like-for-like runs](README.md#repeatable-load-tests) on the same host, then repeat any apparent slowdown. Choose a regression threshold for your deployment. The example uses 15%. Remeasure deployment-specific adapters and real traffic before budgeting for them.
