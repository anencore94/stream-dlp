# StreamRedact benchmark results

Local arm64 macOS, eight reported logical CPUs, CPython 3.12.11, Cargo release builds.
The live worker used the local LiteLLM checkout at `675f6ce964`
(PoC based on callback contract commit `4f453a6a92`). The provider was a loopback mock.

| Artifact | Experiment |
|---|---|
| [core-ab.csv](core-ab.csv) | Same-process Rust A/B, 8 alternating pairs per fixture, 75 ms per arm, 1 KiB input chunks |
| [hook-ab.jsonl](hook-ab.jsonl) | One live LiteLLM worker, 6 fixtures, 100 matched rounds each, 15 warm-up rounds |
| [load-ab.jsonl](load-ab.jsonl) | Closed-loop Rust and PyO3 with both engines, 9 fixtures, 3 repeats of 1 s each |

The [paired Linux LiteLLM tool argument profile](litellm-tool-arguments/README.md) includes both installed builds, pure-hook costs across workloads, HTTP results and raw timing samples.

## Hook result

The wall time starts inside the guardrail callback. Each incremental cost is the median of
within-round differences from the no-op arm. Raw p95 includes the control work.

| Allow fixture | Incremental median, reference → optimized | Raw p95, reference → optimized |
|---|---:|---:|
| 1 KiB, 2 rules | 8.40 → 7.12 µs | 12.71 → 11.54 µs |
| 64 KiB, 2 rules | 26.29 → 18.63 µs | 31.54 → 23.67 µs |
| 64 KiB, 64 rules | 480.27 → 18.54 µs | 526.62 → 24.71 µs |
| 64 KiB, 16 rules, dense near misses | 309.77 → 59.25 µs | 341.50 → 67.38 µs |
| 64 KiB, 16 rules, dense near misses and wider gap | 347.17 → 94.50 µs | 384.08 → 112.50 µs |
| 1 MiB, 2 rules | 272.04 → 163.46 µs | 314.17 → 194.38 µs |

The 64 KiB / 64-rule arm's median hook thread CPU was 481.46 → 19.77 µs. Its paired change
in HTTP round-trip time was 448.25 µs, with the raw HTTP medians at 6.26 and 5.83 ms. HTTP
latency includes JSON parsing, proxy dispatch and mock I/O. The no-op arm still goes
through LiteLLM's callback dispatcher, so these hook figures exclude dispatcher cost.
Each arm's control traffic checked response status and mock POST count, including
regex and proximity denials with zero provider POSTs.

The larger speedups apply to the checked synthetic rule sets. The multi-pattern
implementation can use more memory or different search strategies for other policies.
The benchmark does not extrapolate to arbitrary policies or real provider latency.

### Rule-count sweep

[hook-rule-count.jsonl](hook-rule-count.jsonl) holds input and proximity distance
fixed at 64 KiB and 12 bytes. The allow fixture has no keyword candidates.
Half the rules are regexes and half are proximity pairs. Each row uses 100
matched rounds in the same worker.

| Total rules | Incremental median, reference → optimized | Median paired hook saving |
|---:|---:|---:|
| 2 | 26.33 → 19.04 µs | 7.75 µs |
| 4 | 41.40 → 18.50 µs | 23.06 µs |
| 8 | 70.60 → 19.21 µs | 52.42 µs |
| 16 | 127.54 → 18.58 µs | 109.83 µs |
| 32 | 244.96 → 18.29 µs | 227.15 µs |
| 64 | 474.92 → 18.81 µs | 455.69 µs |

The optimized hook won 97 of 100 rounds at two rules and all 100 rounds at
each higher count. Paired savings summarize within-round differences.

## Sustained-load result

Each value is the median across three independent repetitions. RSS is the
sampled whole-process peak, including the language runtime and benchmark driver.

| 64 KiB scenario | Backend | Ops/s, reference → optimized | p95, reference → optimized | CPU µs/op, reference → optimized | RSS MiB, reference → optimized |
|---|---|---:|---:|---:|---:|
| 64 rules, 1 client | Rust | 2,196 → 115,204 | 490.46 → 8.71 µs | 454.91 → 8.68 | 6.39 → 7.27 |
| 64 rules, 1 client | PyO3 | 2,238 → 101,487 | 477.96 → 9.83 µs | 447.09 → 9.86 | 27.67 → 29.16 |
| 2 rules, 16 clients | Rust | 283,660 → 498,116 | 51.12 → 28.00 µs | 26.49 → 14.95 | 9.27 → 9.48 |
| 2 rules, 16 clients | PyO3 | 114,204 → 144,019 | 497.62 → 358.92 µs | 33.80 → 23.74 | 29.89 → 31.95 |

## Python incremental calls

On Apple M2 with CPython 3.12.11, both APIs scanned the same presliced 64 KiB field using one bounded regex and one keyword-proximity rule. The input had no matches. Each streaming field included session creation, the Python loop and `finish()`. Each batch field used one `scan_chunks()` call on the same list. This measures local scanner calls and excludes network I/O, policy compilation and chunk creation.

The ranges below are the lower and higher medians from two runs, one with ascending chunk sizes and one with descending sizes. Each median summarizes 30 paired rounds. The last column is calculated within pairs and includes Python loop and session costs.

| Chunk bytes | Pushes per field | Batch µs/field | Incremental µs/field | Extra ns/chunk |
|---:|---:|---:|---:|---:|
| 1 | 65,536 | 915.15–998.84 | 5156.11–5776.56 | 64.7–71.8 |
| 8 | 8,192 | 136.35–143.47 | 652.53–703.45 | 63.0–68.7 |
| 64 | 1,024 | 23.49–24.10 | 87.39–91.36 | 62.3–65.3 |
| 256 | 256 | 12.30–13.80 | 28.13–30.62 | 61.7–65.8 |
| 1,024 | 64 | 9.41–9.91 | 13.10–13.61 | 57.5–58.5 |
| 4,096 | 16 | 8.25–9.09 | 9.16–10.07 | 57.5–62.1 |
| 16,384 | 4 | 7.92–8.53 | 8.18–8.72 | 44.0–63.4 |
| 65,536 | 1 | 7.68–8.31 | 7.74–8.56 | 62.8–63.4 |

A separate empty-input calibration timed a bound `push(b"")` and subtracted an empty Python loop. The median was 72.6 ns/call in the first run and 64.7 ns/call in the second. The p95 of the per-round means was 426.8 and 66.1 ns respectively. Small differences at large chunk sizes should be read at the precision of these runs.

[Ascending raw pairs](python-stream.json) · [Descending raw pairs](python-stream-reverse.json) · [Reproduction commands](../README.md#compare-python-streaming-calls-with-batched-scans)

## Chat Completions request ingestion

Apple M2, macOS 27.2.1 arm64, 8 logical CPUs, CPython 3.12.11 and LiteLLM 1.110.0. One request at a time, one bounded identifier regex and one keyword-proximity rule. “Late match” differs from the allowed near miss in one byte of the final input chunk. Allowed requests go through the ordinary pre-call hook in both arms.

**Loopback HTTP.** Each entry gives p50 / p95 wall time in milliseconds across 24 requests after three warm-ups. The mock receives the body of every allowed request and zero bytes for each denial. The client and both servers share one host.

| Body / client chunk | Verdict | Existing pre-call (ms) | Ingress + pre-call (ms) |
| --- | --- | ---: | ---: |
| 4 KiB / 1 KiB | Allow | 6.40 / 8.19 | 6.21 / 8.10 |
| 4 KiB / 1 KiB | Late match | 3.31 / 3.81 | 0.57 / 0.66 |
| 1 MiB / 16 KiB | Allow | 13.35 / 14.37 | 15.80 / 16.82 |
| 1 MiB / 16 KiB | Late match | 5.47 / 5.84 | 2.50 / 2.89 |

**Request handling and process memory.** The in-process ASGI comparison supplies exact 16 KiB receive events and ends at the response. Each latency cell gives p50 / p95 over 40 requests. RSS cells give sampled peak minus idle, in MiB, with one fresh process per arm and fixture. Idle RSS after imports ranged from 221.6 to 223.4 MiB. The gateway and allocator remain warm across the memory samples.

| Body / verdict | Existing pre-call (ms) | Ingress + pre-call (ms) | Existing RSS growth (MiB) | Ingress RSS growth (MiB) |
| --- | ---: | ---: | ---: | ---: |
| 1 MiB / allow | 0.51 / 0.58 | 4.06 / 4.59 | 2.53 | 1.45 |
| 1 MiB / late match | 0.52 / 0.55 | 2.51 / 2.86 | 2.56 | 0.08 |
| 4 MiB / allow | 2.13 / 2.33 | 16.43 / 17.75 | 17.52 | 14.06 |
| 4 MiB / late match | 2.11 / 2.33 | 8.99 / 11.86 | 17.50 | 0.08 |

For the 1 MiB allow with 16 KiB input, the median decoded-field scan took 0.15 ms. Feeding wire bytes through the decoder and scanner took 0.40 ms. Holding the same request and replaying it to a draining consumer with a fixed allow took 3.11 ms. The complete ingress also pays LiteLLM’s parse and final pre-call cost on allow. Its 64 KiB spool threshold moved larger inputs to temporary files. A 4 MiB allow replayed 4 MiB from that file. A 4 MiB late match retained the request until the verdict and replayed zero bytes.

Batching small writes reduced the number of disk-worker submissions. For a 1 MiB allow, holding all other settings fixed, the median complete ASGI path with 1 KiB receives took 78.84 ms with one write per event and 5.04 ms with 64 KiB batches. With 16 KiB receives it took 7.48 and 4.08 ms respectively. The 1 MiB default path made 15 disk writes after its first 64 KiB rolled over.

With 8,192 snowmen in the same 96 KiB decoded field, literal UTF-8 produced 98,362 request bytes and `\u2603` escapes produced 122,938. The median decoder-plus-scan times were 0.097 and 0.209 ms respectively. These fixtures use the streaming parser’s supported fields. Fallback parsing, rewrites and concurrent clients have different allocation and latency costs.

[Raw times, spool counters and RSS observations](chat-ingress.json) · [Reproduction and measurement boundaries](../README.md#compare-chat-completions-request-ingestion)

## Spool thresholds and concurrency

Apple M2, macOS arm64, CPython 3.12.11, LiteLLM 1.110.0. A client sends exactly 1 MiB of JSON in 16 KiB chunks. Every timed request ends in the same near miss and reaches the loopback provider. The baseline is the ordinary parsed pre-call path. Each ingress arm uses that same final hook on allow.

Each HTTP cell contains 128 requests from two interleaved campaigns. Throughput counts requests per active wave second. The two RSS columns come from a separate gateway-only ASGI run. They give the median increase over post-import idle RSS in three fresh processes per cell. The pause occurs while every client is one chunk short of EOF. The peak includes the interval when every parsed request is live.

| Concurrent uploads | Spool limit | HTTP p50 (ms) | HTTP p95 (ms) | Active req/s | RSS growth at upload pause (MiB) | Peak RSS growth (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | Parsed pre-call | 9.83 | 10.23 | 101.0 | 1.31 | 2.53 |
| 1 | 64 KiB | 13.11 | 14.12 | 75.7 | 0.14 | 1.31 |
| 1 | 256 KiB | 13.01 | 14.21 | 76.1 | 0.14 | 1.31 |
| 1 | 1 MiB | 10.39 | 10.79 | 95.7 | 0.11 | 1.34 |
| 4 | Parsed pre-call | 41.02 | 44.07 | 91.5 | 5.30 | 11.91 |
| 4 | 64 KiB | 49.40 | 53.11 | 76.7 | 0.38 | 9.02 |
| 4 | 256 KiB | 50.15 | 54.99 | 75.4 | 0.36 | 9.00 |
| 4 | 1 MiB | 43.43 | 46.51 | 87.1 | 0.58 | 6.88 |
| 8 | Parsed pre-call | 84.00 | 91.60 | 87.9 | 10.59 | 25.33 |
| 8 | 64 KiB | 101.24 | 109.66 | 73.8 | 0.86 | 20.97 |
| 8 | 256 KiB | 101.35 | 117.69 | 72.9 | 1.03 | 21.80 |
| 8 | 1 MiB | 87.97 | 94.87 | 84.4 | 5.80 | 16.03 |

With one client, raising the spool limit from 64 KiB to 1 MiB reduced median overhead over pre-call from 3.28 to 0.56 ms. The 256 KiB setting still spilled this body to disk. The 1 MiB setting kept it in memory and improved p50 and p95 at all three concurrency levels. The earlier 2.45 ms overhead above came from a different run. This sweep isolates the HTTP client in its own process and disables the per-receive synchronization probe during timing.

At the eight-upload pause, the 1 MiB limit held 7.875 MiB of request data in memory. At both lower limits, 7.5 MiB was in temporary files and 0.375 MiB in pending write buffers. RSS measures the entire process and reflects allocator reuse and which live allocations overlap during replay and parsing. The lower measured overall peak for the 1 MiB arm coexists with higher in-flight memory use while clients are uploading. The threshold applies per request to the whole wire body, including JSON framing and escapes.

The wire regression exercised all nine threshold/concurrency combinations with a last-chunk denial. With eight clients, seven successful requests delivered 7,340,081 provider body bytes while the eighth stayed paused. Completing that upload returned HTTP 400 and added zero provider connections and zero body bytes at every threshold.

[Reproduction](../README.md#tune-the-spool-for-concurrent-uploads) · [HTTP waves and per-request latency](spool-latency.json) · [Memory trials and spool counters](spool-memory.json) · [Wire test](../../integration/test_chat_ingress.py)

## Admission limits on allowed requests

The release-candidate source build ran on Apple M2 with LiteLLM 1.110.0 and CPython 3.12.11. Both ingress arms used the same scanner, 1 MiB spool, 1 MiB wire bodies and 16 KiB client chunks. The capped arm accepted up to 1 MiB and eight concurrent uploads. Each run measured 128 HTTP requests for each arm at each concurrency, in two shuffled campaigns. Each allowed request made one connection and delivered 1,048,583 body bytes to the mock provider.

| Concurrent uploads | HTTP path | Run 1 p50 / p95 (ms) | Run 2 p50 / p95 (ms) |
| ---: | --- | ---: | ---: |
| 1 | Parsed pre-call | 11.37 / 15.36 | 10.78 / 13.21 |
| 1 | Ingress and final pre-call | 11.86 / 15.78 | 11.39 / 12.98 |
| 1 | Ingress with both limits and final pre-call | 11.82 / 16.42 | 11.35 / 12.66 |
| 8 | Parsed pre-call | 95.39 / 242.59 | 90.81 / 100.51 |
| 8 | Ingress and final pre-call | 96.26 / 166.48 | 93.90 / 102.03 |
| 8 | Ingress with both limits and final pre-call | 95.30 / 109.48 | 95.46 / 112.69 |

Each value includes the full loopback exchange, JSON decoding, inspection and provider response. The workload uses one local gateway worker and one mock provider. The configured concurrency limit equals the highest tested client count. The wire tests separately exercise HTTP 413 and 429 and assert zero provider bytes.

[Run 1](ingress-limits-rc1.json) · [Run 2](ingress-limits-rc1-repeat.json) · [Reproduce](../README.md#measure-admission-checks-on-allowed-uploads)

## Coding agent file reads

The development wheel `0.2.0.dev1` ran on Apple M2, macOS arm64 and Python 3.12.11. The 256 synthetic reference files occupied 51,664 bytes. The index used 570,832 heap bytes at each tested width. Its hash table rounds capacity up to a power of two. Each session also keeps a byte window and the corresponding original offsets.

Each category has 16 template variants. A copied implementation is labeled protected even after renaming. Imports shared across projects are labeled public. The raw baseline requires a literal window of the same width before whitespace removal.

| Window | Raw precision / recall | Normalized precision / recall | Reformatted copies found | Partial copies found | Renamed copies found | Shared imports blocked |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 48 | 66.7% / 50% | 75% / 75% | 16 | 16 | 0 | 16 |
| 64 | 100% / 50% | 100% / 75% | 16 | 16 | 0 | 0 |
| 96 | 100% / 25% | 100% / 50% | 16 | 0 | 0 | 0 |

All normalized policies also found the 16 verbatim copies and allowed all 16 unrelated samples. The 64-byte setting separated these particular imports from these partial excerpts. The results depend on the length and repetition of the fixtures. Evaluate shared code and ordinary refactors on representative projects before choosing a threshold.

At width 64, clean tool results had these local costs. The two policy columns time the Python tool-result API. The streaming column measures the code-only scan with 4 KiB chunks. No HTTP or model call is involved.

| Clean output | Regex + pair p50 | With code p50 / p95 | With code CPU per call | With code throughput | Streaming code p50 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 KiB | 0.79 µs | 4.94 / 6.54 µs | 5.38 µs | 189.73 MiB/s | 4.25 µs |
| 64 KiB | 12.06 µs | 274.23 / 294.04 µs | 276.44 µs | 226.50 MiB/s | 262.08 µs |
| 1 MiB | 156.75 µs | 4,415.10 / 4,656.58 µs | 4,406.71 µs | 226.27 MiB/s | 4,290.50 µs |

[Reproduce](../README.md#coding-agent-file-reads) · [Measurements and category counts](code-excerpts.json) · [Independent Rust oracle](../../tests/code.rs)
