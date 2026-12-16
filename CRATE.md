# StreamRedact

Remove sensitive bytes from a stream even when a match spans multiple reads. Compile a policy once and create a redactor per logical field. The matcher retains a bounded suffix between chunks. Streaming deletion and replacement can release earlier bytes. For zero provider bytes on denial, buffer the entire request and scan before sending.

```sh
cargo add streamredact@0.2.1
```

```rust
use streamredact::Policy;

let policy = Policy::compile(&[r"DEMO-[0-9]{6}"], &[]).unwrap();
let mut redact = policy.redactor();
let mut out = Vec::new();
redact.push(b"ticket DEMO-12", &mut out).unwrap();
redact.push(b"3456 closed", &mut out).unwrap();
redact.finish(&mut out).unwrap();
assert_eq!(out, b"ticket  closed");
```

The second argument to `Policy::compile` is the list of proximity rules. Call `finish` at the end of every field. Use `Policy::replacer_shared` for a visible marker. Patterns ignore ASCII case by default. Decode structured fields before inspection and re-encode them for transport.


[API documentation](https://docs.rs/streamredact) · [Python and CLI](https://pypi.org/project/streamredact/) · MIT

Migrating from stream-dlp 0.2.0? Change the dependency to `streamredact` and replace `stream_dlp::` imports with `streamredact::`.
