# LiteLLM tool arguments on Apple silicon

The full [workflow comparison](../../litellm/README.md#tool-argument-profiling) ran locally on macOS arm64, CPython 3.12.11 and LiteLLM 1.115.0.dev1. It compared the original decoder at `a28ae75` with the 0.2.0 candidate at `f4aadec`. The Rust path for flat string objects was already present in the base branch of PR 1. This measures the cumulative change since the older decoder. The [Ubuntu run](../litellm-tool-arguments/README.md) used an earlier candidate.

## What took time

The old 1 MiB allow case spent 791.93 µs decoding JSON in an isolated measurement. The Rust scan on pre-encoded fields took 59.91 µs. The candidate's native decoder returned the string fields in 92.01 µs. Each stage was measured independently. The complete pre-call medians below include validation, encoding and scanning on an already parsed Chat request.

| Workload | Before µs | Candidate µs |
| --- | ---: | ---: |
| Empty async hook | 0.12 | 0.12 |
| 32 B text, plain hook | 1.12 | 1.17 |
| 32 B text, agent hook | 1.71 | 1.71 |
| 32 B tool argument | 11.12 | 9.54 |
| 64 KiB tool argument | 70.54 | 26.71 |
| 1 MiB tool argument | 897.67 | 215.31 |
| 1 MiB tool argument, 64 rules | 1095.54 | 396.19 |
| 1 MiB escaped late match | 896.04 | 249.73 |
| 1 MiB nested argument | 898.48 | 960.52 |
| 64 KiB newline-heavy argument | 124.67 | 133.48 |

Each of the 21 cases had 256 samples per build over two passes in alternating order. Decisions and fixture hashes matched across all runs. Nested objects and heavily escaped strings still use the Python fallback. They ran more slowly in this trial.

## What reached the provider

In each build, 384 allowed synthetic requests arrived once and 384 denied requests added zero connections, requests and body bytes at the loopback provider. The 1 MiB allow HTTP median changed from 14.97 to 13.97 ms with one client and 102.85 to 96.81 ms with eight. The 32 B allow case with eight clients went from 60.63 to 69.53 ms. Timings vary with load. No inference service was involved.

[Comparison](comparison.json) · [Dependencies](environment.txt) · [Before 1](before-0.json) · [After 1](after-0.json) · [After 2](after-1.json) · [Before 2](before-1.json)
