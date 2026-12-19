# JSON wire input to masked JSON output

The [driver](src/main.rs) compares two paths through the same Rust policy on an Apple M2, macOS 27.2.1, Rust 1.100.0, release build. The baseline reads the full input slice into serde_json 1.0.157 Value, applies the existing StreamRedact replacer to each content string and serializes the document. The streaming path reads via a BufReader of the indicated capacity and edits only `$.messages[*].content`. Both reuse a preallocated output vector. The benchmark checks exact bytes and replacement counts before timing on compact fixtures in sorted key order. Arbitrary JSON can have different spacing, key order or escape spellings after a serde_json round trip.

Median nanoseconds per document over seven batch means. Each batch repeats the same input 1,024, 16 or 3 times for 1 KiB, 64 KiB or 1 MiB respectively. The order alternates. Ratio is whole divided by stream. Results near 1× may be noise. Excludes policy compilation, transport, disk and inference. Both use in-memory inputs, so the timing comparison does not measure time to first output.

| Decoded size | Content | Read bytes | Whole ns | Stream ns | Ratio |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1024 | clean | 256 | 3,114 | 2,258 | 1.38× |
| 1024 | clean | 8192 | 4,666 | 1,148 | 4.06× |
| 1024 | late | 256 | 3,610 | 2,314 | 1.56× |
| 1024 | late | 8192 | 2,586 | 790 | 3.27× |
| 1024 | escaped | 256 | 5,513 | 7,543 | 0.73× |
| 1024 | escaped | 8192 | 4,270 | 5,228 | 0.82× |
| 1024 | dense | 256 | 6,079 | 5,498 | 1.11× |
| 1024 | dense | 8192 | 5,933 | 5,685 | 1.04× |
| 65536 | clean | 256 | 45,708 | 21,171 | 2.16× |
| 65536 | clean | 8192 | 45,992 | 21,533 | 2.14× |
| 65536 | late | 256 | 48,919 | 21,062 | 2.32× |
| 65536 | late | 8192 | 43,997 | 20,697 | 2.13× |
| 65536 | escaped | 256 | 167,427 | 238,005 | 0.70× |
| 65536 | escaped | 8192 | 174,286 | 253,010 | 0.69× |
| 65536 | dense | 256 | 328,052 | 317,450 | 1.03× |
| 65536 | dense | 8192 | 289,148 | 274,377 | 1.05× |
| 1048576 | clean | 256 | 679,861 | 302,777 | 2.25× |
| 1048576 | clean | 8192 | 643,930 | 291,541 | 2.21× |
| 1048576 | late | 256 | 672,666 | 307,125 | 2.19× |
| 1048576 | late | 8192 | 670,222 | 310,458 | 2.16× |
| 1048576 | escaped | 256 | 2,439,472 | 3,528,263 | 0.69× |
| 1048576 | escaped | 8192 | 2,414,764 | 3,471,333 | 0.70× |
| 1048576 | dense | 256 | 4,478,916 | 4,440,166 | 1.01× |
| 1048576 | dense | 8192 | 4,428,916 | 4,375,513 | 1.01× |

Clean repeats plain log text. Late adds a single final ticket. Escaped includes one newline every eight decoded bytes in the prefix and the same late match. Dense repeats one ticket per 16 bytes. The stream took longer in all six escape-heavy cases. It keeps the spelling and locations of escapes so untouched bytes can pass through unchanged. Dense cases spend most of their work finding and replacing the same matches in both paths. [Raw timings](m2.csv) include the wire lengths.

## Memory and verification

A [separate pipeline](rss.sh) sends a single clean string from Python through stdin to a fresh release example, writing to /dev/null. Median maximum RSS for the Rust process was 3.11 MiB at each of 1, 16 and 64 MiB, three runs each. This excludes the generator and does not bound RSS for escaped or arbitrary workloads. [Raw memory readings](rss.txt).

Run from the repository root. The Python differential replay compares decoded messages and untouched metadata against a full Python regex substitution on 10,000 generated fields.

```sh
cargo test --locked --release -p streamredact
cargo build --release --locked --example json_stream
python3 -I benchmarks/json-stream/check.py
cargo run --release --locked --manifest-path benchmarks/json-stream/Cargo.toml
sh benchmarks/json-stream/rss.sh  # macOS
```
