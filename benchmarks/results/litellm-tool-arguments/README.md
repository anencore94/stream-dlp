# LiteLLM tool argument inspection on Linux

The [full CI experiment](https://github.com/anencore94/streamredact/actions/runs/48756901440) compared baseline `a28ae75` and candidate `8636f89` on one Ubuntu 24.04 runner with LiteLLM 1.115.0.dev1. Both wheels used the same prebuilt, decoded Chat requests and application dependencies. The [method and scenarios](../../litellm/README.md#tool-argument-profiling) describe the alternating build order and wire checks.

For the 1 MiB permitted string argument, standalone standard-library JSON decoding took 735.8 µs in the baseline. Its Rust scan over the already encoded raw and decoded fields took 53.3 µs. In the candidate, decoding and returning the string fields took 99.7 µs. These stage medians time individual operations on prepared inputs. The following medians time the complete pre-call callback, with 256 samples per build and case.

| Request and policy | Before µs | After µs |
| --- | ---: | ---: |
| Async pass-through | 0.127 | 0.130 |
| Read model name | 0.159 | 0.163 |
| 32 B free text, plain hook | 1.507 | 1.545 |
| 32 B tool argument | 15.21 | 12.22 |
| 64 KiB tool argument | 65.22 | 23.65 |
| 1 MiB tool argument, one rule | 898.46 | 276.19 |
| 1 MiB tool argument, 64 rules | 1,078.78 | 462.60 |
| 1 MiB argument, late escaped match | 905.51 | 366.17 |
| 1 MiB nested argument | 909.57 | 916.21 |
| 64 KiB newline-heavy argument | 169.04 | 170.44 |

For the permitted 1 MiB tool argument, HTTP p50 with one client was 24.59 ms before and 24.88 ms after. With eight clients it was 171.68 ms before and 167.85 ms after. Both values cover the complete request to a live LiteLLM proxy and loopback provider. Each build blocked 384 measured HTTP calls across the paired load cases. Those calls added zero provider connections, requests and body bytes in both builds.

[Comparison](comparison.json) · [Dependencies](environment.txt) · [Before, first pass](before-0.json) · [After, first pass](after-0.json) · [After, second pass](after-1.json) · [Before, second pass](before-1.json)
