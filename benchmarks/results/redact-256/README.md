# Redacting frequent matches in 256-byte reads

On one Apple M2 thread, **all 20 dense cases exceeded 5 GiB/s** in both full runs. With 64 general regex rules, throughput increased from 3.1011 to 5.9852 GiB/s. The slowest dense case at this chunk size was 128 mixed IDs at 5.7417 GiB/s, or 41.52 ns per chunk. A 5 GiB/s rate allows 47.68 ns per 256 bytes.

The [fixture](../../redact/src/main.rs) places 2,047 matches in a 256 KiB field, starting five bytes before each 128-byte stride boundary. The general regex workload combines alternatives, a separator class and bounded repetition. It qualifies for the column matcher. These results apply to these patterns, the measured CPU and the in-memory writer. They do not establish a throughput floor for arbitrary regexes, network sinks or other hardware.

## Dense throughput

Each cell shows the previous and current input rates in GiB/s. The median speedup over the 20 cases was 2.07×. The slowest individual run medians were 5.7153 GiB/s in [A](engines-a.csv) and 5.7450 GiB/s in [B](engines-b.csv).

| Rules | 1 | 16 | 64 | 128 |
| --- | ---: | ---: | ---: | ---: |
| Literal | 5.029 → 7.140 | 5.168 → 7.261 | 4.517 → 7.184 | 4.565 → 6.359 |
| Fixed ID | 3.093 → 6.395 | 2.959 → 6.310 | 3.138 → 6.347 | 3.001 → 6.201 |
| Variable ID | 2.842 → 6.281 | 2.581 → 6.235 | 2.806 → 6.240 | 2.789 → 6.029 |
| Mixed ID | 3.030 → 5.989 | 2.405 → 5.913 | 2.533 → 5.939 | 2.133 → 5.742 |
| General regex | 2.990 → 5.835 | 3.097 → 6.043 | 3.101 → 5.985 | 2.636 → 6.065 |

## All 415 cases

The [previous comparison](../redact-followup/README.md) had 23 cases at least 5% slower than its predecessor. We identified those cases using the archived throughput values before comparing any new times. All 23 beat both earlier versions in this run. Their median ratio to the immediate predecessor was 1.590×, with a minimum of 1.264×. The comparison script labels these rows with `original_regression=1`.

| Workload | Cases | Faster | Slower | At least 5% slower | Median ratio |
| --- | ---: | ---: | ---: | ---: | ---: |
| Clean | 95 | 88 | 7 | 1 | 1.066× |
| Sparse | 80 | 79 | 1 | 0 | 1.093× |
| Dense | 80 | 75 | 5 | 0 | 1.201× |
| Near miss | 80 | 80 | 0 | 0 | 1.340× |
| Log | 80 | 77 | 3 | 0 | 1.236× |
| Total | 415 | 399 | 16 | 1 | 1.169× |

The one drop above 5% was a clean 1 KiB read with 16 general rules, from 26.4458 to 24.5895 GiB/s (−7.02%). It was outside the original group of 23. A [separate check](general-clean.csv) ran the same clean field in all six orderings of the three builds. Each process performed 40 warm-up batches and 25 timed batches of 150 fields. The median of the six rates was 27.4800 GiB/s for the previous build and 26.9438 GiB/s for the current build (−1.95%). The slowdown persisted at a smaller magnitude. We kept the original matrix result in the totals.

The redactor led the tested peer adapters in 399 of 415 cases and in all 20 dense 256-byte cases. This is a separate comparison from the version counts above. The peers were Rust regex 1.13.2, regex-automata 0.4.19, PCRE2 JIT and, for literals, Aho-Corasick 1.1.5. The copy-only control is excluded. Each adapter produced the expected bytes before timing and after every measured batch. The [whole-field oracle tests](../../../tests/redact.rs) separately check overlaps, boundaries and arbitrary bytes.

## What changed

[Sample counts](profiles.csv) come from repeating the same 64-rule fixtures and `Engine::run` in batches of eight for 4.2 seconds with a reused output vector. macOS `sample` observed each run at 1 ms intervals for three seconds. The output was checked after the loop. The sampled rates are separate from the full matrix.

- On the previous general regex build, 1,467 of 2,234 main-thread samples landed in column emission or its callback, 355 in memory moves and 98 in the absence probe. Resolving a crossing match required scanning a join and then the body.
- [Short reads](../../../src/redact/short.rs) now collect trigger positions once and verify the original bytes. They can release settled spans in the same call. A short clean read with a pending prefix can use one write.
- [Packed keys](../../../src/redact/fixed.rs) can avoid linear probing when a collision-free layout is available. An incompatible second byte on a sampled literal candidate helps select the two-column filter on noisy logs.
- The final general regex profile attributed 1,834 of 2,252 samples to the inlined runner and 349 to memory moves. Inlining changes attribution. A zero in the leaf counts means the symbol was absent from the reported list of leaves with at least five samples.

The trade-off is scratch space. In these cases, per-stream state rose from 74–86 to 449–455 bytes including the reserved buffer. At most 15 original bytes were retained between calls, with zero steady-state allocations. State excludes the shared policy, allocator overhead, regex caches and the reused output vector. See the [release and error contract](../../../docs/stream-redaction.md).

## Reproduction

Run these commands from the repository root with the three revisions available, Rust 1.100.0 and a JIT-enabled PCRE2. The replay includes a warm-up using the short core-only suite before each measured run. Only the final build runs the peers. We used macOS 27.2.1 arm64, Apple M2, 8 GiB of memory and no core pinning. Times include redactor construction, every push, output copies and finish. Policy compilation, network traffic and the separate latency probe are excluded.

```sh
python3 -I benchmarks/redact/compare_256.py > /tmp/redaction-256.csv
python3 -I benchmarks/redact/summarize.py benchmarks/results/redact-256 > /tmp/redaction-engines.csv
sh benchmarks/redact/replay_256.sh
```

| Run order | Revision | Measurements |
| --- | --- | --- |
| 1 and 6 | Earlier engine `4b3b404` | [A](baseline-a.csv) · [B](baseline-b.csv) |
| 2 and 5 | Previous engine `6d10ccd` | [A](previous-a.csv) · [B](previous-b.csv) |
| 3 and 4 | Current engine `22465fc` and peers | [A](engines-a.csv) · [B](engines-b.csv) |

The [replay](../../redact/replay_256.sh) checks that the manifest, lockfile and workload sources are identical. The [comparison](../../redact/compare_256.py) pools 18 field times per case and engine and converts the median to GiB/s. Each case carries equal weight. The largest measured individual push p99 across the 20 dense cases was 84 ns. Individual push timings have coarse resolution around 42 ns.

## Request blocking

`STREAMREDACT_TEST_KAGENT=1 ./scripts/check-scenarios.sh` passed locally on the final Rust code with 72 Rust tests and 156 Python tests across 27 suites, plus the kagent v1.0.1 client. The [LiteLLM tests](../../../integration/test_litellm_unified.py) used the installed wheel, CPython 3.12.11 and LiteLLM 1.113.0. Blocked Chat, Responses and Messages requests added zero provider connections, POSTs and body bytes. Both streaming and non-streaming 1 MiB tool arguments were blocked on a late match and delivered on a near miss. Stream and disk tests sent zero body bytes on final denial and 523 bytes on the allowed control. The whole-request block path is unchanged. Incremental deletion can release clean bytes before the final verdict.
