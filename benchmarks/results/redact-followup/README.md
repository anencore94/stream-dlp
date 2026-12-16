# Dense regex deletion and the 53 original regressions

The [original matrix](../stream-redaction/README.md) identified 53 configurations where the first optimization was slower than the initial Rust redactor. We kept those 53 case keys fixed, then rebuilt all three versions and reran the same 415 cases. The results here supersede the old performance numbers for the new code. See the [API and profile](../../../docs/stream-redaction.md) for the matcher limits and the separate block contract.

## Dense general regex results

On a single Apple M2 thread, the 64-rule, 4 KiB case improved from **0.672 to 7.301 GiB/s** (10.86×). A 256 KiB field contains 2,047 matches. The clock includes stream creation, chunk handling, deletion, output copies and finish. A match starts five bytes before each 128-byte stride boundary. The two prefix alternatives, separator class and bounded character class in this [fixture](../../redact/src/main.rs) qualify for the new fixed-width plan. Arbitrary regular expressions can still require the general fallback.

| Rules | 32 B | 256 B | 4 KiB | 64 KiB | Previous 4 KiB | Best other engine at 4 KiB |
| ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1 | 0.803 | 3.116 | 6.549 | 7.038 | 1.158 | PCRE2 JIT 3.205 |
| 16 | 0.800 | 3.106 | 7.616 | 7.741 | 1.112 | PCRE2 JIT 2.017 |
| 64 | 0.806 | 3.124 | 7.301 | 7.611 | 0.672 | regex-automata 0.956 |
| 128 | 0.872 | 2.591 | 7.026 | 7.544 | 0.865 | regex-automata 0.987 |

Throughput is in GiB/s of input. All four rule counts exceeded 5 GiB/s at 4 KiB and 64 KiB. The 32 B and 256 B cases remained below 5 GiB/s. At 64 rules and 4 KiB, amortized time was 522.51 ns per chunk. The higher of the two measured individual push p99s was 583 ns.

## Original regressions

| Family | Original cases | Faster than initial | Faster than previous | Median ratio to previous |
| --- | ---: | ---: | ---: | ---: |
| General regex | 32 | 32 | 32 | 2.92× |
| Fixed IDs | 12 | 12 | 12 | 1.95× |
| Mixed IDs | 8 | 8 | 8 | 2.23× |
| Literals | 1 | 1 | 0 | 0.992× |
| All | 53 | 53 | 52 | 2.42× |

The one close result was the 64-rule literal case with clean 64 KiB chunks. The matrix gave 40.10, 41.85 and 41.49 GiB/s for the initial, previous and current builds. An [additional warmed check](long-clean.csv) rotated the three builds through all six possible orders. Each process used 40 warm-up batches and 25 timed batches of 150 fields. The medians of the six trials were 40.34, 41.58 and 41.82 GiB/s. The direction of the sub-1% difference changed. Treat it as inconclusive. The original matrix value is retained in the count.

## All 415 cases

- The new version exceeded the initial implementation in 415 cases. Against the previous optimization it won 312 and lost 103. The median ratio to the previous version was 1.041×. There were 23 losses above 5%, including four above 10%. The largest was clean general regex input at 16 rules and 8 B per chunk, down from 0.405 to 0.315 GiB/s.
- It beat the fastest tested peer in 378 cases, including 80 of 83 general regex cases. The peers were regex, regex-automata, PCRE2 JIT and, for literals, Aho-Corasick. The copy-only control is excluded. Cases have equal weight regardless of traffic mix. Small differences can change across runs.
- At 64 rules, 4 KiB and dense matches, literals ran at 8.61 GiB/s, fixed IDs at 6.27, variable IDs at 6.26, mixed IDs at 5.42 and general regexes at 7.30. Across all loads and rule counts at 4 KiB, 90 of 100 reached 5 GiB/s.
- Warmed push and finish made zero heap allocations in all cases. The persistent stream state measured 74–86 bytes for these rule widths. The shared compiled tables, scratch space on the call stack (including 32 candidate offsets), allocator overhead, regex caches and output vector are excluded. The full 1,024-byte rule limit has a larger memory requirement.

## Reproduce

Use the [comparison script](../../redact/compare.py) to validate all six CSV files, the separate warmed check and the original 53 case keys. It prints one row per case. The `original_*` columns refer to the historical data. The `initial`, `previous` and `current` columns are measurements from this rerun.

```sh
python3 -I benchmarks/redact/compare.py > /tmp/redaction-changes.csv
python3 -I benchmarks/redact/summarize.py benchmarks/results/redact-followup > /tmp/redaction-engines.csv
sh benchmarks/redact/replay.sh
```

The last command rebuilds each version in a temporary directory. It requires the Git history, Rust and a JIT-enabled PCRE2. The [runner](../../redact/replay.sh) uses the same harness and locked dependencies from `4b3b404` for each build. Test machine and flags match the [original method](../stream-redaction/README.md). There was no core pinning. No network calls or policy compilation were timed.

| Execution order | Code | Raw measurements |
| --- | --- | --- |
| 1 and 6 | Initial deletion API, `9b68eda` | [A](baseline-a.csv) · [B](baseline-b.csv) |
| 2 and 5 | Previous optimizations, `4b3b404` | [A](previous-a.csv) · [B](previous-b.csv) |
| 3 and 4 | Current code, `5e30d2b`, plus peers | [A](engines-a.csv) · [B](engines-b.csv) |

Each result pools the 18 field times from two runs of nine rounds and converts the median to GiB/s. Every engine must produce the exact expected bytes before timing and at the end of each timed batch. The separate provider integration tests use the whole-request block path. Streaming deletion can release clean bytes before EOF and cannot roll them back.

## Provider verification

`STREAMREDACT_TEST_KAGENT=1 ./scripts/check-scenarios.sh` passed on the final core locally with CPython 3.12.11, LiteLLM 1.113.0 and the pinned kagent v1.0.1 client. The run passed 67 Rust tests and 156 Python tests across 27 suites. The [loopback tests](../../../integration/test_litellm_unified.py) observed no new provider connections, posts or body bytes on blocked Chat, Responses and Messages requests. Streaming and non-streaming 1 MiB tool arguments were blocked on a late match and reached the provider on a near miss. Stream and disk reads sent zero bytes on a last-fragment denial, with a 523-byte allowed control.
