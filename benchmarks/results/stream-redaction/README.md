# Removing byte ranges while streaming

This is the original baseline. The [follow-up comparison](../redact-followup/README.md) measures the newer matcher and revisits the same 53 regressions.

[API and contract](../../../docs/stream-redaction.md) · [Workloads and adapters](../../redact/src/main.rs) · [Measurement validator](../../redact/summarize.py)

On one Apple M2, StreamRedact had the highest median throughput among the tested deletion engines in **305 of 415** configurations. The median speedup over the initial streaming implementation was **2.04×**. It reached at least 5× in 44 configurations and regressed in 53. Counts give each configuration equal weight. Close rankings can change across runs.

With 64 rules, 4 KiB chunks and 2,047 deletions per field, variable-length IDs took 60.74 µs per chunk initially and 0.615 µs after optimization. The initial implementation could search each rule again to resolve different ends at one start. The optimized layout verifies the short prefix and the decimal run directly. In the same workload the general regex family took 5.76 µs per chunk and lost to regex-automata. The mixed-ID log case and fixed-ID near misses also slowed down against the initial implementation. PCRE2 JIT led on literal near misses.

## Stretch targets

These targets apply to the single-threaded Rust byte API. For the 5× challenge we multiplied the throughput goal by five and divided the time and memory budgets by five. A target of zero allocations stays zero.

| Metric | Target | Clean fields | All loads at the same chunk size |
| --- | ---: | --- | --- |
| 4 KiB throughput | ≥5 GiB/s | 20/20, 7.99–31.09 GiB/s | 75/100 |
| 4 KiB amortized time | ≤1 µs | 20/20, 123–477 ns | 84/100 |
| 4 KiB individual push p99 | ≤1 µs | 20/20, 166–666 ns | 75/100 |
| 32 B amortized time | ≤100 ns | 20/20, 10.30–55.02 ns | 92/100 |
| 32 B individual push p99 | ≤100 ns | 19/20, 42–166 ns | 73/100 |

The 128-rule general regex missed the clean 32 B p99 target. The clock ticks in roughly 42 ns steps. Sub-tick differences in individual calls are unreliable. Chunk time divides the median field time by the number of chunks and includes stream setup and finish. The p99 column reports the worse of two independent p99 measurements, each with at least 1,024 separately timed pushes.

All 415 cases used **74–86 bytes** of stream state against the 819-byte goal. They retained at most 15 original bytes between pushes and made zero allocator calls during a warmed push/finish pass. [Allocation accounting](../../redact/src/allocations.rs) adds the struct and requested heap bytes at construction. One scratch allocation occurs at creation. Shared compiled policies, warmed matcher caches, allocator overhead and preallocated output are excluded. These patterns have widths of 8–14 bytes. A maximum-width rule of 1,024 bytes uses 2,106 bytes on this build and exceeds the goal.

## Throughput at 64 rules and 4,096-byte chunks

Rates are in GiB/s of input. The last column gives the optimized engine's individual push p99 in ns. Aho-Corasick only handles the literal family here.

| Family | Load | Initial | StreamRedact | regex | regex-automata | PCRE2 JIT | Aho-Corasick | p99 ns |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Literal | clean | 22.7532 | 30.2171 | 23.807 | 23.8008 | 16.2162 | 27.1287 | 167 |
| Literal | sparse | 16.303 | 24.9089 | 19.3103 | 17.6221 | 13.5965 | 20.4574 | 208 |
| Literal | dense | 2.045 | 8.9384 | 2.6398 | 2.2099 | 2.3437 | 2.8375 | 708 |
| Literal | near | 4.1334 | 5.2681 | 4.0502 | 4.0548 | 17.0062 | 4.1569 | 834 |
| Literal | log | 4.0217 | 7.1694 | 4.516 | 4.1452 | 8.5909 | 5.2892 | 625 |
| Fixed ID | clean | 25.92 | 30.1557 | 1.2849 | 7.0783 | 16.4128 | – | 167 |
| Fixed ID | sparse | 20.0995 | 22.573 | 1.2718 | 5.9275 | 12.3707 | – | 209 |
| Fixed ID | dense | 2.4724 | 6.3837 | 0.7869 | 1.1544 | 1.3252 | – | 750 |
| Fixed ID | near | 8.2108 | 7.0753 | 1.4636 | 1.5272 | 0.4928 | – | 709 |
| Fixed ID | log | 2.2908 | 6.1947 | 2.761 | 3.8031 | 0.7972 | – | 667 |
| Variable ID | clean | 6.9451 | 30.2278 | 1.2744 | 7.0139 | 15.7778 | – | 167 |
| Variable ID | sparse | 1.548 | 21.6506 | 1.2248 | 5.7822 | 12.2526 | – | 209 |
| Variable ID | dense | 0.0628 | 6.2076 | 0.684 | 1.0963 | 1.2354 | – | 667 |
| Variable ID | near | 1.4399 | 3.9076 | 1.2745 | 1.5228 | 0.4557 | – | 1125 |
| Variable ID | log | 0.4515 | 6.0657 | 2.6367 | 3.486 | 0.7921 | – | 708 |
| Mixed ID | clean | 8.5941 | 15.1337 | 0.5948 | 8.7285 | 17.9041 | – | 375 |
| Mixed ID | sparse | 6.2849 | 16.9308 | 0.5918 | 6.722 | 13.2339 | – | 292 |
| Mixed ID | dense | 1.0097 | 5.549 | 0.5203 | 1.0856 | 1.3967 | – | 750 |
| Mixed ID | near | 1.8848 | 4.094 | 0.5465 | 1.7924 | 0.3764 | – | 1292 |
| Mixed ID | log | 4.0644 | 3.3303 | 0.5337 | 4.0277 | 0.1318 | – | 1250 |
| General regex | clean | 6.6835 | 29.1724 | 0.5605 | 6.6473 | 14.1745 | – | 167 |
| General regex | sparse | 5.0549 | 4.9124 | 0.5705 | 5.3072 | 9.8548 | – | 875 |
| General regex | dense | 0.6955 | 0.6619 | 0.5014 | 0.8983 | 0.8564 | – | 13584 |
| General regex | near | 1.2283 | 1.2421 | 0.5921 | 1.245 | 0.2947 | – | 4417 |
| General regex | log | 2.9234 | 2.9276 | 0.5662 | 3.362 | 0.6404 | – | 1875 |

## Chunk sweep at 16 rules with clean input

StreamRedact throughput in GiB/s.

| Chunk bytes | Literal | Fixed ID | Variable ID | Mixed ID | General regex |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 0.1193 | 0.0657 | 0.0632 | 0.0631 | 0.0266 |
| 8 | 0.6403 | 0.4154 | 0.4145 | 0.347 | 0.4418 |
| 32 | 2.8202 | 1.6871 | 1.6911 | 1.5392 | 1.7891 |
| 256 | 15.8527 | 11.4232 | 11.3861 | 9.0642 | 12.6747 |
| 1024 | 27.0663 | 26.0844 | 25.9063 | 13.7453 | 26.7478 |
| 4096 | 29.3438 | 29.9688 | 30.185 | 15.1206 | 29.3357 |
| 65536 | 39.4555 | 41.4923 | 41.4033 | 17.1605 | 39.56 |

## What was timed

- Local macOS 27.2.1, Apple M2, aarch64, rustc 1.100.0, locked release builds, one thread without core pinning. Results describe synthetic, repeatedly scanned 256 KiB fields. Disk, network, Python, JSON decoding, policy compilation and cold-start costs are excluded.
- 1, 16, 64 and 128 rules × 32, 256, 4,096 and 65,536 bytes × five families × five loads, plus 1, 8 and 1,024 bytes at 16 rules on clean input. A clean field has no inserted candidates. Sparse and dense use 63 and 2,047 matches respectively, starting five bytes before stride boundaries. Near misses have an invalid last character every 64 bytes. Synthetic logs have frequent punctuation and 255 hits with varying offsets.
- Literal markers, six-digit IDs, 2–8 digit IDs, mixed prefixes with different punctuation and a trailing letter, and a general regex with alternation and character classes. The last family exercises the regular matcher when the mandatory-byte filter cannot dismiss a region.
- Rust regex 1.13.2, regex-automata 0.4.19, PCRE2 10.49 JIT via pcre2 0.2.11, and Aho-Corasick 1.1.5. The adapters retain a bounded tail and can skip to a hit's end because the fixtures contain no overlapping matches. The redactor handles overlapping spans in separate [differential tests](../../../tests/redact.rs). Rankings compare these specific adapters and include output copies to a reused vector. Copy-only measures a no-scan control on clean and near-miss inputs and is excluded from rankings.
- Every engine must match the independently constructed expected output before timing and at the end of every timed batch. A pilot chooses repetitions per round. Engine order rotates across nine rounds. The execution order was [initial A](baseline-a.csv), [optimized and peers A](engines-a.csv), [optimized and peers B](engines-b.csv), [initial B](baseline-b.csv). Pooling uses the median of 18 field times per engine and case before calculating throughput.

## Reproduction

From the repository root, replay all 4,666 recorded engine rows into 2,333 pooled rows.

```sh
python3 -I benchmarks/redact/summarize.py benchmarks/results/stream-redaction > /tmp/redaction-summary.csv
```

PR #1 at `2d45329` had no streaming deletion API. The baseline is the first correct deletion implementation at `9b68eda`. Both builds use the identical harness and lockfile from `cd3b3fa`. Rebuilding both requires these commits in the local history and a JIT-enabled PCRE2. Omit the optional feature for the smaller CI smoke test without PCRE2.

```sh
set -eu
d=$(mktemp -d)
for version in 9b68eda cd3b3fa; do
    mkdir "$d/$version"
    git archive "$version" | tar -xf - -C "$d/$version"
    git archive cd3b3fa benchmarks/redact | tar -xf - -C "$d/$version"
    CARGO_TARGET_DIR="$d/target" cargo build --locked --release --features pcre2 \
        --manifest-path "$d/$version/benchmarks/redact/Cargo.toml"
    cp "$d/target/release/redact-compare" "$d/$version-bin"
done
"$d/9b68eda-bin" --full --core-only > "$d/baseline-a.csv"
"$d/cd3b3fa-bin" --full > "$d/engines-a.csv"
"$d/cd3b3fa-bin" --full > "$d/engines-b.csv"
"$d/9b68eda-bin" --full --core-only > "$d/baseline-b.csv"
python3 -I benchmarks/redact/summarize.py "$d" > "$d/summary.csv"
```

## Correctness and provider checks

- `cargo test --locked --release -p streamredact --test redact` passed all ten tests on Rust 1.85.0 and 1.100.0. They exercise partial writes, failures, binary data, overlapping matches, every split point in small fields, random partitions, checksums, proximity rules and a long stream.
- `STREAMREDACT_TEST_KAGENT=1 ./scripts/check-scenarios.sh` passed locally with CPython 3.12.11 and LiteLLM 1.113.0. There were 61 Rust tests including doctests and 156 Python tests across 27 suites, plus the pinned kagent v1.0.1 client. [Request blocking](../../../integration/test_litellm_unified.py) added zero connections, body bytes or posts for Chat, Responses and Messages. Both streaming and non-streaming 1 MiB tool arguments with a late match were blocked. Near matches reached the loopback provider. Stream and disk input paths also recorded zero body bytes on final denial and 523 bytes for the one-byte near miss.
- The deletion API releases settled bytes. Zero total provider bytes on denial depends on holding the entire request for the separate block decision.
