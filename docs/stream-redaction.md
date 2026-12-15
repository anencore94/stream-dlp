# Delete matches from a stream

A log forwarder needs to release ordinary bytes while withholding matching fields, even if a record is split inside an identifier. Compile one Rust `Policy`, create a `Redactor` for each decoded field, and send every chunk to `push`. Call `finish` at the field boundary. Pass the same writer to every call.

```rust
use stream_dlp::Policy;
let p = Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[])?;
let mut output = Vec::new();
let mut r = p.redactor();
r.push(b"completed DEM", &mut output)?;
r.push(b"O-123456 at noon", &mut output)?;
r.finish(&mut output)?;
assert_eq!(output, b"completed  at noon");
```

## Contract

- For each rule and original byte offset, use the match chosen by the regex at that start, including greediness and alternative order. Delete the union of these ranges, so a second overlapping rule can extend a deletion. Only original bytes are inspected. Deletion can join unrelated fragments into new text.
- A rule matching a bounded expression, a proximity pair or a checksum-validated number participates in deletion. Standalone code and rename indexes and normalized comparison views have separate APIs. Never use offsets from a normalized view to edit original data.
- One push can write multiple slices or none. Retained data between calls is bounded by the maximum match width plus one original byte for word boundaries. Release depends on input progress. Callers own backpressure and framing. A write error is terminal and previous writes cannot be recalled. Finish does not flush the sink.
- The output is arbitrary bytes. Decode and re-encode structured fields outside the engine. For an all-or-nothing decision, keep the existing whole-request hold and `Policy::scan` path. A streaming writer cannot guarantee zero total bytes on a later denial.

## When bytes leave the stream

Let `W` be the largest possible match in the policy. With no other information, a start is safe to decide once `W` bytes and the next byte for a possible word boundary are available. The next push only joins a short prefix to the previous tail. Most of a large input is read directly from the caller's slice. The stream reserves `2 × (W + 1)` scratch bytes once, including temporary space for that join. On a 64-bit build with 56 bytes of inline state, a 1,024-byte rule needs 2,106 bytes including scratch and can retain 1,025 original bytes between calls.

If every rule requires one of a few literal bytes at a known offset, the engine can emit earlier when those bytes are absent. Short, compatible ASCII keys and bounded decimal suffixes can also use a packed lookup followed by exact verification. Other patterns use the policy matcher. A long chunk with many matches can make many writes. Use a buffered writer for a socket or file.

Keep removal and denial separate. A service requiring a final block decision must withhold the complete request, including any rewritten bytes, until approval. The Rust deletion API is opt-in and leaves the HTTP adapters' existing block behavior intact.

## Dense fixed-width regexes

The redactor can compile equal-width byte expressions with alternatives, bounded exact repetitions and disjoint character classes into per-position lookup tables. A bitmap stores the accepted combinations. For example, `(?:AB|CD)[:;][0-9]{2}` can delete `AB:12` and `CD;34` while preserving `AD:12`. Each candidate is checked against the complete combination and applicable ASCII word boundaries. The original block scanner is unchanged.

The plan accepts at most 16 positions, 512 expanded alternatives and a 16-bit combination index. It needs a position with one or two possible bytes. Incompatible rules, ambiguous classes, varying widths and checksums keep the existing matching paths. The lookup tables are shared by streams. Each scan uses a temporary batch of up to 32 candidate offsets on the stack. No offset is retained after that scan. On little-endian AArch64 with NEON, the screen processes 64 starts together. An eight-byte implementation and a scalar tail cover shorter ranges and other machines.

### CPU profile

The [general workload](../benchmarks/redact/src/main.rs) uses alternatives, character classes and repetition. A focused local runner repeated the same `Fixture::make("general", 64, "dense")` and `Engine::run` in batches of eight for 4.2 seconds with 4 KiB chunks and a reused output vector, then compared the output with the fixture. macOS `sample` recorded the main thread at 1 ms intervals for three seconds on an M2. These are leaf samples, not exclusive stage timings.

| Build | Samples | Most common leaf functions | Throughput during sampling |
| --- | ---: | --- | ---: |
| Initial redactor optimizations at `4b3b404` | 2,212 | Teddy candidate search 1,150, forward and reverse regex searches 373, memmove 200 | 0.65 GiB/s |
| Batched column verification | 2,292 | Column emission and verification 1,884, memmove 287 | 6.90 GiB/s |

`cargo test --release --locked -p stream-dlp --lib --test redact` passed 3 unit and 12 integration tests on Rust 1.85.0 and 1.100.0. The tests compare candidate order against scalar filtering and final output against independent whole-field regex searches. Use the full benchmark for unsampled comparisons.

## Negative matches and noisy logs

For short decimal identifiers, the redactor can discard a candidate if the required digit is already known to be invalid or the initial letter is wrong. A candidate with an incomplete ending still waits for more input. This lets a small chunk following an almost-matching identifier skip the join buffer. Long stretches of punctuation use the same two-position screen as the regex plan. The full verifier still decides every deletion.

On AArch64 with NEON, long single-byte probes compare 256 bytes per iteration. Other platforms and short tails use the portable byte search. `cargo test --locked --release -p stream-dlp --lib --test redact` passed on Rust 1.85.0 and 1.100.0. The 15 redaction tests include a marker shifted through every lane and valid IDs immediately following dense near misses. Large fragments with repeated delimiters are filtered in batches by checking the delimiter and a second mandatory position. A valid match crossing the last lane or the next chunk still reaches the exact matcher.

## Reproduce

Run `cargo test --locked --release --test redact` for split points, greedy expressions, binary data, overlapping matches, errors and independent whole-field comparisons. Run `cargo run --release --locked --manifest-path benchmarks/redact/Cargo.toml --features pcre2 -- --full` to compare equivalent output on literals, fixed and variable IDs and mixed regexes. See the [updated matrix and reproduction steps](../benchmarks/results/redact-followup/README.md) and the [original baseline](../benchmarks/results/stream-redaction/README.md) for engine versions, per-workload results and the distinction between push latency and throughput.
