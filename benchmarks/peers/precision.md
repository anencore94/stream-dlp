# Agent policy precision and cost

A coding agent reads a log or a source file. Its runtime wants to suppress card-shaped order ID false alarms, recognize consistently renamed source and combine only relevant recent signals. The controls can be enabled independently. See [working examples and limits](../../docs/precision.md).

## Decisions on labeled fixtures

| Scenario | Baseline | Optional policy |
| --- | --- | --- |
| 24 positive fields, 32 negatives | Shape regexes caught 24 and flagged six invalid test cards | Luhn on the card rule caught 24 with zero false alarms |
| 64 protected snippets, 32 controls | A 64-byte CodeIndex found 48 and missed all 16 renames | Adding a 24-token RenameIndex found all 64. Both allowed every control |
| Eight sessions with three prohibited combinations | Any two of three markers blocked six sessions | Postal and birth markers within three fields blocked exactly the three labeled sessions |

The checks reuse the [peer corpus](corpus.py) and [source fixtures](../code_excerpts.py). The eight session labels specify the new, narrower policy. Changing the policy changes what counts as a false alarm. The [integration suite](../../integration/test_precision.py) also compares 2,500 proposed turns to an independent replay of accepted fields. These results cannot estimate real-world error rates.

**Trade-off.** Checking a clean 64 KiB test log cost 255 µs median with the byte index alone and 518 µs with both indices. This is 100 installed Python calls per arm in shuffled order after five warm-ups, using 256 reference files. Choose the extra detector when variable renames matter. On 1,024 active sessions, traced Python allocations per session were 407.7 bytes without signals and 469.8 bytes with three signals at turn 32. The latter was 469.5 bytes at turn one. The measurement excludes native allocations, compiled policies, preallocated keys and process overhead.

## Identifier scanner

A restricted layout allows the scanner to search for the delimiter, check the digit suffix and boundaries, then look up the case-folded name. This applies when multiple rules have the form `\bNAME-[0-9]{6}\b`, share the same delimiter, ASCII name width and digit count, and carry no checksum checks. The supported delimiters are `-`, `_`, `:`, `/` and `#`. Name and digit widths are each 1–64. Mixed layouts use the general matcher. [Differential tests](../../tests/precision.rs) cover boundaries, duplicates, case, chunk cuts and fallback.

The table shows the native 32-rule arm with 64 KiB fields. Measurements are on macOS arm64 with eight logical CPUs, Rust 1.100.0 release, StreamRedact 0.2.0-dev.5, Python 3.12.11 and binding 0.2.0.dev7.

| Input | Workers | Matcher | p50 µs | p95 µs | Fields/s | CPU µs/field | Peak RSS MiB |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| Clean | 1 | General | 7.79 | 8.08 | 126,919 | 7.88 | 6.25 |
| Clean | 1 | Specialized | 1.67 | 2.25 | 565,304 | 1.77 | 5.80 |
| Repeated near misses | 1 | General | 91.88 | 95.29 | 10,815 | 92.41 | 6.33 |
| Repeated near misses | 1 | Specialized | 14.33 | 27.71 | 55,049 | 18.17 | 5.88 |
| Repeated near misses | 8 | General | 98.42 | 293.17 | 41,567 | 132.22 | 12.98 |
| Repeated near misses | 8 | Specialized | 28.71 | 36.75 | 217,344 | 23.59 | 11.25 |

[All 36 paired measurements](../results/peers/precision.json) include clean fields, a final-byte match and dense near misses at 1 KiB, 64 KiB and 1 MiB, with 32 or 128 patterns and one or eight workers. Dense negatives repeat a final-digit mismatch. The general arm uses equivalent noncapturing groups around each pattern to bypass the layout recognizer in the same binary. Both pass the shared controls before timing. The [native harness](src/main.rs) warms each worker, times repeated scans of a hot buffer in a fresh process, and reports process CPU and high-water RSS. The driver alternates arm order and records the median of five trials. Sample counts per trial are 8,192, 512 and 128 respectively. The measured advantage depends on the rule shape, delimiter frequency, input distribution and hardware.

## Run from the repository root

Use a Python 3.12 virtual environment with Cargo available.

```sh
python -m pip install --config-settings=maturin.build-args=--locked ./bindings/python
cargo build --release --locked --manifest-path benchmarks/peers/Cargo.toml
python -I integration/test_precision.py -v
python -E -s benchmarks/peers/precision.py > precision-local.json
```

For a quick correctness check use `--smoke`. The [peer workflow](../../.github/workflows/peer-comparison.yml) runs it on relevant changes, with a full run available manually. Timing on shared runners is informational. The [original comparison](README.md) retains its historical shape-only controls and timings.
