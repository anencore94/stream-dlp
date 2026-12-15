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

## Reproduce

Run `cargo test --locked --release --test redact` for split points, greedy expressions, binary data, overlapping matches, errors and independent whole-field comparisons. Run `cargo run --release --locked --manifest-path benchmarks/redact/Cargo.toml --features pcre2 -- --full` to compare equivalent output on literals, fixed and variable IDs and mixed regexes. See the [measured matrix and reproduction steps](../benchmarks/results/stream-redaction/README.md) for engine versions, per-workload results and the distinction between push latency and throughput.
