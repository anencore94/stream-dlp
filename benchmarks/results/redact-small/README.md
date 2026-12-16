# Streaming deletion on short reads

On one Apple M2 thread, **all 100 cases with 32-byte reads got faster**. The median throughput increase was 29.5%. For 256-byte reads with frequent matches, all 20 cases exceeded 5 GiB/s. Two 64 KiB cases regressed by at least 5%.

This [workload](../../redact/src/main.rs) streams each 256 KiB field into a reused vector. The dense case removes 2,047 matches, one every 128 bytes, with markers starting five bytes before a stride boundary. The general patterns combine alternatives, separator classes and bounded repetition. They qualify for the column matcher.

## What changed

- [Short reads](https://github.com/anencore94/streamredact/pull/8) combine overlapping vector masks at their original offsets. A late candidate can stay pending while the redactor settles earlier positions.
- [Clean reads](https://github.com/anencore94/streamredact/pull/9) shift small pending suffixes with two word loads. Multi-separator policies can search large blocks with a single lookup table when every separator has a distinct low nibble.
- [Near misses](../../../src/redact/short.rs) use a 64-byte local array for 32 candidate offsets. The previous array used 128 bytes for 16 offsets on this CPU. The scanner checks the required digit and, where applicable, the following letter class. Candidates with insufficient input stay pending. The 33rd candidate triggers a full scan of the original bytes before output.

For a clean read of at least 256 bytes, the writer may get separate calls for the previous suffix and the current slice. This saves a copy in memory. A sink that performs a system call per write can pay more for it. See the [streaming contract](../../../docs/stream-redaction.md) for buffering and error handling.

## Same 415 conditions

The table compares each published four-decimal throughput with the corresponding measurement of `d98769e`. Each case has equal weight. The last column is the median of the per-case throughput ratios. One 4 KiB near miss tied at the published precision. The 1 B, 8 B and 1 KiB groups cover only 16-rule clean input.

| Chunk | Cases | Faster | Slower | ≥5% slower | Median ratio |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 B | 5 | 4 | 1 | 0 | 1.670× |
| 8 B | 5 | 3 | 2 | 0 | 1.000× |
| 32 B | 100 | 100 | 0 | 0 | 1.295× |
| 256 B | 100 | 77 | 23 | 0 | 1.039× |
| 1 KiB | 5 | 5 | 0 | 0 | 1.155× |
| 4 KiB | 100 | 90 | 9 | 0 | 1.019× |
| 64 KiB | 100 | 74 | 26 | 2 | 1.004× |
| All | 415 | 353 | 61 | 2 | 1.042× |

| Workload | Cases | Faster | Slower | ≥5% slower | Median ratio |
| --- | ---: | ---: | ---: | ---: | ---: |
| Clean | 95 | 86 | 9 | 0 | 1.073× |
| Sparse | 80 | 76 | 4 | 0 | 1.061× |
| Dense | 80 | 60 | 20 | 2 | 1.014× |
| Near miss | 80 | 62 | 17 | 0 | 1.026× |
| Log | 80 | 69 | 11 | 0 | 1.046× |

The [comparison script](../../redact/compare_256.py) freezes the 23 original regressions from the [archived comparison](../redact-followup/README.md). All 23 were faster than both older builds in this replay. The median gain over the immediate predecessor was 3.74% with a minimum of 0.53%. Small differences can be sensitive to run order.

The new redactor beat the fastest tested peer adapter in 401 of 415 cases, including all 80 dense cases. The peers were Rust regex 1.13.2, regex-automata 0.4.19, PCRE2 JIT and Aho-Corasick 1.1.5 for literals. The copy-only control is excluded. The largest measured per-stream state was 455 bytes with at most 15 input bytes retained between calls and no steady-state allocations. State excludes shared policy data, allocator overhead, regex caches and output storage.

## Frequent matches

Each cell shows previous → current GiB/s. For 32-byte reads the median ratio was 1.613×. For 256-byte reads it was 0.997×. Nine 256-byte cases improved and eleven slowed by at most 1.4%. Both runs cleared 5 GiB/s at 256 bytes with individual minima of 5.7088 and 5.7211 GiB/s. The 32-byte cases remain below that rate.

| Read | Family | 1 rule | 16 rules | 64 rules | 128 rules |
| --- | --- | ---: | ---: | ---: | ---: |
| 32 B | Literal | 1.394 → 1.574 | 1.422 → 1.587 | 1.383 → 1.554 | 1.384 → 1.555 |
| 32 B | Fixed ID | 1.337 → 2.213 | 1.402 → 2.215 | 1.336 → 2.199 | 1.325 → 2.205 |
| 32 B | Variable ID | 1.288 → 1.842 | 1.296 → 1.925 | 1.289 → 1.883 | 1.291 → 1.909 |
| 32 B | Mixed ID | 1.340 → 2.203 | 1.048 → 2.145 | 1.071 → 2.144 | 1.049 → 2.113 |
| 32 B | General regex | 1.379 → 2.226 | 1.371 → 2.227 | 1.383 → 2.228 | 1.363 → 2.228 |
| 256 B | Literal | 7.266 → 7.471 | 7.191 → 7.467 | 7.273 → 7.465 | 6.289 → 6.435 |
| 256 B | Fixed ID | 6.244 → 6.379 | 6.155 → 6.343 | 6.136 → 6.358 | 6.019 → 6.272 |
| 256 B | Variable ID | 6.210 → 6.138 | 6.181 → 6.095 | 6.157 → 6.139 | 6.109 → 6.051 |
| 256 B | Mixed ID | 6.010 → 6.125 | 5.895 → 5.864 | 5.906 → 5.887 | 5.765 → 5.714 |
| 256 B | General regex | 6.087 → 6.010 | 6.092 → 6.010 | 6.091 → 6.015 | 6.095 → 6.019 |

## Profiling

[Leaf samples](profiles.csv) came from a separate release runner using the same fixture, engine and reused vector. It repeated eight fields per batch for 4.2 seconds, checked the output and reported the field count. macOS `sample` recorded the process at 1 ms intervals for three seconds. Counts include only leaves listed at least five times. Inlining moves work between symbols, so a zero does not prove the work disappeared.

- For 64 general rules at 32 bytes with frequent matches, memory moves went from 677 of 2,195 samples to 401 of 2,244. The measured throughput in the full matrix rose from 1.3826 to 2.2275 GiB/s.
- For 64 mixed rules at the same frequency and read size, the original profile showed 368 samples searching for an absent trigger and 257 trimming the tail. In the final profile, the inlined push path accounted for 1,489 of 2,255 samples.
- For clean 1 KiB reads with 16 general rules, the baseline showed 840 memory-move samples and 771 trigger-search samples out of 2,188. Memory moves remained substantial at 1,012 of 2,161 in the final profile.

## Separate checks

Each [focused replay](../../redact/replay_256.sh) tests all six orderings of the three builds. Each process warms up for 40 batches and times 25 batches of 150 fields. The table shows the median of the six process rates. These measurements leave the matrix unchanged.

| Case | Full matrix GiB/s | Six-order check GiB/s |
| --- | ---: | ---: |
| [General regex, 16 rules, clean 1 KiB](general-clean.csv) | 25.4647 → 26.5932 | 26.911 → 26.918 |
| [Literal, 16 rules, dense 64 KiB](literal-16.csv) | 11.2920 → 10.6628 | 10.606 → 10.651 |
| [Literal, 128 rules, dense 64 KiB](literal-128.csv) | 9.2301 → 8.7622 | 8.732 → 8.713 |

The clean 1 KiB case was the only regression above 5% in the [prior report](../redact-256/README.md). Its apparent 4.43% improvement in the new matrix fell to 0.03% in isolation. The two dense literal cases changed by −5.57% and −5.07% in the matrix, then +0.42% and −0.22% in isolation. The focused measurements do not support a persistent change of that magnitude. Both literal cases were still slower than the earlier `6d10ccd` in the focused runs.

## Reproduction

Run the [replay](../../redact/replay_256.sh) from the repository root with the three revisions available and PCRE2 JIT enabled. It verifies that the benchmark manifest, lockfile, fixtures, adapters and allocation counter are identical across the builds. The default mode still reproduces the [earlier 256-byte comparison](../redact-256/README.md).

```sh
python3 -I benchmarks/redact/compare_256.py benchmarks/results/redact-small > /tmp/changes.csv
python3 -I benchmarks/redact/summarize.py benchmarks/results/redact-small > /tmp/engines.csv
sh benchmarks/redact/replay_256.sh small
```

| Order | Build | Samples |
| --- | --- | --- |
| 1 and 6 | Earlier engine `6d10ccd` | [A](baseline-a.csv) · [B](baseline-b.csv) |
| 2 and 5 | Previous release branch `d98769e` | [A](previous-a.csv) · [B](previous-b.csv) |
| 3 and 4 | New engine `85d138b` plus peers | [A](engines-a.csv) · [B](engines-b.csv) |

The host was an Apple M2 with 8 GiB of memory running macOS 27.2.1 arm64 and Rust 1.100.0 in release mode. Each timed case ran on one unpinned thread after a separate core warm-up suite. We pooled the nine field times from each of the two runs per engine and computed throughput from the median of those 18 times. Construction, pushes, copies and finish count toward the time. Policy compilation, network traffic and individual push timing probes are excluded. These measurements apply to this machine, sink and pattern set.

## Correctness and blocking

The [whole-field oracle tests](../../../tests/redact.rs) cover changing chunk sizes, overlapping matches, every trigger lane in 16–32 byte reads, bursts of 31–33 candidates, partial output failure and probes with colliding low nibbles. The Rust redaction suite passed on 1.85.0 and 1.100.0. The benchmark checks every adapter's output before timing and after each timed batch.

The [LiteLLM tests](../../../integration/test_litellm_unified.py) exercise a separate whole-request block path. Incremental deletion can release clean bytes before EOF. A caller requiring zero bytes on denial must hold the entire request until the final verdict.

The local run of `STREAMREDACT_TEST_KAGENT=1 ./scripts/check-scenarios.sh` passed 80 Rust tests and 156 Python tests in 27 suites, plus the kagent v1.0.1 client. With the installed wheel, CPython 3.12.11 and LiteLLM 1.113.0, blocked Chat, Responses and Messages requests added zero provider connections, POSTs and body bytes. Streaming and non-streaming 1 MiB tool arguments were denied on a late match and delivered on the allowed control. Stream and disk tests each recorded zero bytes on denial and 523 on the one-byte near miss.
