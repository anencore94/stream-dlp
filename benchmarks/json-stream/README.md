# JSON wire input to masked JSON output

The [driver](src/main.rs) compares two paths through the same Rust policy on an Apple M2, macOS 27.2.1, Rust 1.100.0, release build. The baseline reads the full input slice into serde_json 1.0.157 Value, applies the existing StreamRedact replacer to each content string and serializes the document. The streaming path reads via a BufReader of the indicated capacity and edits only `$.messages[*].content`. Both reuse a preallocated output vector. The benchmark checks exact bytes and replacement counts before timing on compact fixtures in sorted key order. Arbitrary JSON can have different spacing, key order or escape spellings after a serde_json round trip.

Median nanoseconds per document over seven batch means. Each batch repeats the same input 1,024, 16 or 3 times for 1 KiB, 64 KiB or 1 MiB respectively. The order alternates. Ratios divide the prior stream and current whole-document timings by the optimized stream timing. Results near 1× may be noise. Excludes policy compilation, transport, disk and inference. Both use in-memory inputs, so the timing comparison does not measure time to first output.

## Escape batching

The [call counter](src/bin/profile.rs) wraps the reader outside timing runs. At 1 MiB and 8192-byte reads, escaped input made 262,300 calls to fill_buf before batching and 353 after. At 256 bytes the counts fell from 265,276 to 9,281. Plain counts stayed at 192 and 4,160 respectively. Batching simple escapes amortizes wire copies and UTF-8 checks. Unicode escapes and split scalars still use the original decoder.

[Prior stream](pre-batch.csv) is commit 8e20bb9 on this host. The [current run](m2.csv) uses the same harness and includes the whole-document control. Reproduce the call counts with the profile binary against each core. Timings are separate runs. All six escaped cases improved, while some other cases regressed by up to 7.3%. The smallest differences should be treated as ties.

| Decoded size | Content | Read bytes | Prior ns | Stream ns | Whole ns | Prior/stream | Whole/stream |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1024 | clean | 256 | 1534 | 1449 | 2378 | 1.06× | 1.64× |
| 1024 | clean | 8192 | 809 | 758 | 1812 | 1.07× | 2.39× |
| 1024 | late | 256 | 993 | 960 | 1631 | 1.03× | 1.70× |
| 1024 | late | 8192 | 666 | 670 | 1494 | 0.99× | 2.23× |
| 1024 | escaped | 256 | 4676 | 2194 | 3782 | 2.13× | 1.72× |
| 1024 | escaped | 8192 | 4724 | 1776 | 3806 | 2.66× | 2.14× |
| 1024 | dense | 256 | 4728 | 4768 | 5167 | 0.99× | 1.08× |
| 1024 | dense | 8192 | 4517 | 4543 | 5171 | 0.99× | 1.14× |
| 65536 | clean | 256 | 18723 | 19208 | 40421 | 0.97× | 2.10× |
| 65536 | clean | 8192 | 18093 | 18846 | 40291 | 0.96× | 2.14× |
| 65536 | late | 256 | 18776 | 19307 | 40393 | 0.97× | 2.09× |
| 65536 | late | 8192 | 18148 | 18940 | 40531 | 0.96× | 2.14× |
| 65536 | escaped | 256 | 215450 | 77294 | 153187 | 2.79× | 1.98× |
| 65536 | escaped | 8192 | 227700 | 65151 | 153502 | 3.49× | 2.36× |
| 65536 | dense | 256 | 272315 | 271067 | 281708 | 1.00× | 1.04× |
| 65536 | dense | 8192 | 267059 | 286559 | 300281 | 0.93× | 1.05× |
| 1048576 | clean | 256 | 284680 | 300680 | 644166 | 0.95× | 2.14× |
| 1048576 | clean | 8192 | 283014 | 296569 | 640250 | 0.95× | 2.16× |
| 1048576 | late | 256 | 284639 | 298722 | 651680 | 0.95× | 2.18× |
| 1048576 | late | 8192 | 283472 | 295458 | 638194 | 0.96× | 2.16× |
| 1048576 | escaped | 256 | 3419361 | 1190111 | 2376902 | 2.87× | 2.00× |
| 1048576 | escaped | 8192 | 3391097 | 990902 | 2368791 | 3.42× | 2.39× |
| 1048576 | dense | 256 | 4299472 | 4311236 | 4443125 | 1.00× | 1.03× |
| 1048576 | dense | 8192 | 4282513 | 4303055 | 4465291 | 1.00× | 1.04× |

Clean repeats plain log text. Late adds a single final ticket. Escaped includes one newline every eight decoded bytes in the prefix and the same late match. Dense repeats one ticket per 16 bytes. It keeps the spelling and locations of escapes so untouched bytes can pass through unchanged. Dense cases spend most of their work finding and replacing the same matches in both paths. [Raw timings](m2.csv) include the wire lengths.

## Memory and verification

A [separate pipeline](rss.sh) sends a single clean string from Python through stdin to a fresh release example, writing to /dev/null. Median maximum RSS for the Rust process was 3.11 MiB at each of 1, 16 and 64 MiB, three runs each. This excludes the generator and does not bound RSS for escaped or arbitrary workloads. [Raw memory readings](rss.txt).

Run from the repository root. The Python differential replay compares decoded messages and untouched metadata against a full Python regex substitution on 10,000 generated fields.

```sh
cargo test --locked --release -p streamredact
cargo build --release --locked --example json_stream
python3 -I benchmarks/json-stream/check.py
cargo run --release --locked --manifest-path benchmarks/json-stream/Cargo.toml
cargo run --release --locked --manifest-path benchmarks/json-stream/Cargo.toml --bin profile
sh benchmarks/json-stream/rss.sh  # macOS
```
