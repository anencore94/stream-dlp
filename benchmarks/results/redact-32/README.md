# Streaming deletion with 32-byte reads

A caller feeds 32 bytes per push and writes the surviving bytes to a reused vector. Across the 20 frequent-match cases the [new engine](../../../src/redact/lane.rs) reached **5.0972–6.2142 GiB/s** on one Apple M2 thread. 20 of 20 reached at least 5 GiB/s. The median speedup over `c6b57c6` was 2.57×. At 256 bytes the range was 5.7945–8.3343 GiB/s. Individual runs varied.

The [workload](../../redact/src/main.rs) streams 256 KiB per field. Dense input places 2,047 markers 128 bytes apart, starting five bytes before a stride boundary. The general regex family combines alternatives, a separator class and fixed repetition. Those expressions qualify for the column plan. Different alignments, fallback expressions, CPUs and writers can change the result.

## Bottleneck and implementation

- [CPU samples](profiles.csv) come from separate 4.2 second loops over 64 rules, sampled for three seconds every millisecond with macOS `sample`. For general patterns, 1,638 of 2,456 baseline samples landed in push and 401 in platform memory moves. The new profile had 179 memory-move samples out of 2,222. For variable IDs the count fell from 617/2,389 to 356/2,183. Much of the new path inlines into the runner. A missing symbol can mean the compiler inlined it. Profile timings are excluded from the matrix.
- [Packed keys](https://github.com/anencore94/streamredact/pull/11) try more multipliers at policy compilation. Lookup checks the complete key even when the compiler retains linear probing.
- On little-endian AArch64 with NEON, two vector loads identify the possible starts in one read. A reusable window supplies original left context and a short pending prefix. A late literal can finish on the next push. Ambiguous cases return to the ordinary scanner before writing. The [contract](../../../docs/stream-redaction.md) allows clean bytes to leave before EOF.
- Fixed groups replace the remainder loop for 8–16 byte column checks. A separate call site gives the inlined short scanner a constant length for 256-byte reads.

## Frequent matches

Each cell shows previous → current GiB/s. Both builds used the same harness, field, read sizes and sink.

| Read | Family | 1 rule | 16 rules | 64 rules | 128 rules |
| --- | --- | ---: | ---: | ---: | ---: |
| 32 B | Literal | 1.587 → 6.214 | 1.590 → 5.888 | 1.585 → 5.911 | 1.517 → 6.166 |
| 32 B | Fixed ID | 2.163 → 5.380 | 2.129 → 5.544 | 2.163 → 5.504 | 2.151 → 5.452 |
| 32 B | Variable ID | 1.889 → 5.307 | 1.881 → 5.541 | 1.895 → 5.550 | 1.877 → 5.575 |
| 32 B | Mixed | 2.152 → 5.235 | 2.008 → 5.149 | 2.143 → 5.361 | 2.086 → 5.394 |
| 32 B | General | 2.228 → 5.352 | 2.219 → 5.288 | 2.229 → 5.325 | 2.229 → 5.097 |
| 256 B | Literal | 7.480 → 8.334 | 7.425 → 8.011 | 7.484 → 7.838 | 6.301 → 8.201 |
| 256 B | Fixed ID | 6.211 → 6.485 | 6.069 → 6.670 | 6.177 → 6.643 | 6.113 → 6.462 |
| 256 B | Variable ID | 6.104 → 6.017 | 6.037 → 6.415 | 6.045 → 6.459 | 6.034 → 6.480 |
| 256 B | Mixed | 5.960 → 6.123 | 5.624 → 5.795 | 5.855 → 5.970 | 5.662 → 6.061 |
| 256 B | General | 6.033 → 6.517 | 5.991 → 6.487 | 6.036 → 6.535 | 6.029 → 6.250 |

### Run variation

The first pair of full runs cleared 5 GiB/s in 19/20 dense 32-byte cases. Fixed ID with 16 rules measured 4.9991 GiB/s. We then repeated **all** 415 cases in a different order using the same binaries, keeping every sample. The second pair cleared 18/20. The 36-sample pooled median cleared 20/20. This is a throughput result for this workload. Individual runs can fall below 5 GiB/s.

| Runs | 32 B at least 5 | 32 B minimum | 256 B at least 5 | 256 B minimum |
| --- | ---: | ---: | ---: | ---: |
| A | 19/20 | 4.9694 | 20/20 | 5.9138 |
| B | 18/20 | 4.3363 | 19/20 | 3.0550 |
| C | 18/20 | 2.5702 | 20/20 | 5.5905 |
| D | 18/20 | 4.9843 | 20/20 | 5.7617 |
| AB | 19/20 | 4.9991 | 20/20 | 5.4630 |
| CD | 18/20 | 4.9845 | 20/20 | 5.6111 |
| ABCD | 20/20 | 5.0972 | 20/20 | 5.7945 |

## All 415 cases

The baseline for speedups is the release branch before both changes. Each row gets equal weight. We compare four-decimal rates and report the median of case ratios. Only 16-rule clean fields use 1 B, 8 B or 1 KiB reads.

| Chunk | Cases | Faster | Slower | ≥5% slower | Median ratio |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 B | 5 | 4 | 1 | 1 | 1.076× |
| 8 B | 5 | 5 | 0 | 0 | 1.212× |
| 32 B | 100 | 100 | 0 | 0 | 2.974× |
| 256 B | 100 | 72 | 28 | 4 | 1.035× |
| 1 KiB | 5 | 1 | 4 | 0 | 0.994× |
| 4 KiB | 100 | 33 | 67 | 13 | 0.981× |
| 64 KiB | 100 | 32 | 68 | 6 | 0.990× |
| All | 415 | 247 | 168 | 24 | 1.011× |

| Workload | Cases | Faster | Slower | ≥5% slower | Median ratio |
| --- | ---: | ---: | ---: | ---: | ---: |
| Clean | 95 | 44 | 51 | 8 | 0.997× |
| Sparse | 80 | 46 | 34 | 5 | 1.006× |
| Dense | 80 | 59 | 21 | 1 | 1.031× |
| Near miss | 80 | 55 | 25 | 2 | 1.035× |
| Log | 80 | 43 | 37 | 8 | 1.011× |

StreamRedact beat the fastest tested peer adapter in 402/415 cases and 100/100 at 32 bytes. Peers were Rust regex 1.13.2, regex-automata 0.4.19, PCRE2 JIT and Aho-Corasick 1.1.5 for literals. The copy-only control is excluded. The [comparison](../../redact/compare_256.py) also tracks the [original 23 regressions](../redact-followup/README.md). Versus `c6b57c6`, 20 of these improved and 3 fell by less than 5%.

### Longer checks

To check the variation we ran [a separate driver](../../redact/check_32.sh) on all 20 dense 32-byte cases and all 24 regressions of at least 5%. It uses the same fixture and writer with 150 fields per round, three warm-ups and 25 measured rounds. It runs previous, current, current, previous with the cases reversed in the second pair. The [50 timings per build and case](long.csv) stay separate from the matrix. For 32-byte dense reads, 20/20 reached 5 GiB/s (5.3597–7.4148 GiB/s). Each longer run cleared the target in all 20 cases. Of the 24 regressions, 15 became faster and 9 remained slower by less than 5%. Changes to the driver and code layout can also affect the measurements.

| Family | Rules | Input | Bytes | Matrix change | Long check change |
| --- | ---: | --- | ---: | ---: | ---: |
| literal | 16 | clean | 4096 | -8.23% | +3.99% |
| general | 16 | log | 4096 | -7.73% | +1.45% |
| literal | 64 | log | 4096 | -6.94% | -4.68% |
| literal | 16 | clean | 256 | -6.80% | +1.81% |
| id | 1 | log | 65536 | -6.76% | -2.52% |
| literal | 1 | log | 4096 | -6.46% | +2.56% |
| variable | 1 | log | 4096 | -6.45% | +0.44% |
| general | 128 | sparse | 4096 | -6.33% | +6.43% |
| id | 1 | sparse | 4096 | -6.22% | -3.68% |
| id | 1 | sparse | 65536 | -6.21% | -4.65% |
| literal | 16 | clean | 1 | -6.04% | -2.33% |
| literal | 64 | near | 65536 | -6.00% | -4.28% |
| general | 128 | clean | 4096 | -5.88% | +4.83% |
| literal | 64 | near | 4096 | -5.84% | -3.80% |
| literal | 16 | dense | 4096 | -5.76% | -1.64% |
| literal | 16 | log | 4096 | -5.74% | -2.37% |
| variable | 128 | clean | 4096 | -5.67% | +5.01% |
| mixed | 16 | sparse | 65536 | -5.54% | +5.95% |
| variable | 128 | clean | 256 | -5.52% | +3.52% |
| variable | 16 | clean | 256 | -5.47% | +1.75% |
| general | 16 | log | 65536 | -5.13% | +2.47% |
| general | 128 | clean | 256 | -5.12% | +2.32% |
| id | 16 | log | 4096 | -5.09% | +1.13% |
| general | 128 | sparse | 65536 | -5.02% | +11.18% |

## Reproduction

Run the following from the repository root with all three revisions available. Pass the temporary directory printed by the replay as the final argument for the longer check.

```sh
python3 -I benchmarks/redact/compare_256.py benchmarks/results/redact-32 > /tmp/changes.csv
python3 -I benchmarks/redact/summarize.py benchmarks/results/redact-32 > /tmp/engines.csv
sh benchmarks/redact/replay_256.sh block32
sh benchmarks/redact/check_32.sh /path/to/replay-directory
```

| Role | Revision | Order | Raw rounds |
| --- | --- | --- | --- |
| Previous | [c6b57c6](https://github.com/anencore94/streamredact/commit/c6b57c6) | 2, 5, 9, 10 | [A](previous-a.csv) · [B](previous-b.csv) · [C](previous-c.csv) · [D](previous-d.csv) |
| Key layout only, labeled initial | [1c512b7](https://github.com/anencore94/streamredact/commit/1c512b7) | 1, 6, 8, 11 | [A](baseline-a.csv) · [B](baseline-b.csv) · [C](baseline-c.csv) · [D](baseline-d.csv) |
| Final with peers | [cbeb82a](https://github.com/anencore94/streamredact/commit/cbeb82a) | 3, 4, 7, 12 | [A](engines-a.csv) · [B](engines-b.csv) · [C](engines-c.csv) · [D](engines-d.csv) |

Apple M2, macOS 27.2.1 arm64, Rust 1.100.0 release, one unpinned thread. Each run follows a core warm-up. Rates use the median of all field times, nine per run. Timing includes redactor creation, pushes, output copies and finish. It excludes policy compilation, network traffic and the separately timed push probes. The reported push p99 is the largest per-run p99. There were zero steady-state allocations in all measured core cases. Additional six-order checks for [1 KiB clean regex input](general-clean.csv) and dense 64 KiB literals with [16 rules](literal-16.csv) and [128 rules](literal-128.csv) stay separate.

## Correctness and whole-request blocking

The [Rust tests](../../../tests/redact.rs) cover all trigger positions, literal widths 1–8, regex widths 4–16, mixed chunk sizes, overlapping matches, end of field and partial writer failures. `cargo test --locked --release -p streamredact --lib --test redact` passed 4 unit and 32 integration tests on Rust 1.85.0 and 1.100.0. Each adapter checks its output against the expected bytes before timing and after each timed batch.

`STREAMREDACT_TEST_KAGENT=1 ./scripts/check-scenarios.sh` passed 85 Rust and 156 Python tests across 27 Python suites, plus kagent v1.0.1. The [LiteLLM block tests](../../../integration/test_litellm_unified.py) used the installed wheel and LiteLLM 1.113.0. Denied Chat, Responses and Messages requests added zero provider connections, POSTs and body bytes. Both streaming and non-streaming 1 MiB tool arguments passed the allowed control and blocked a late match. Stream and disk controls delivered 523 bytes on a one-byte near miss. Whole-request blocking holds the request until the verdict. Incremental deletion may release an earlier clean prefix.
