# Stream DLP

Inspect byte chunks for bounded regular expressions and nearby keywords. Compile a policy once, share it across requests, and open a new scan for each field. The Rust library has no Python or gateway dependency.

## Install for Rust

The Rust crate uses the MIT license. For registry installations of version 0.1.1, use `stream-dlp = "0.1.1"` in `[dependencies]`.

With read access to the private repository, add this dependency to your application's `Cargo.toml`. Cargo can use your existing Git credential helper with `CARGO_NET_GIT_FETCH_WITH_CLI=true`.

```toml
[dependencies]
stream-dlp = { git = "https://github.com/anencore94/stream-dlp.git", tag = "v0.1.1" }
```

```rust
use stream_dlp::{Hit, Policy};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let policy = Policy::compile(
        &[r"\bDEMO-[0-9]{6}\b"],
        &[("account", "transfer", 12)],
    )?;
    let mut field = policy.scan();
    field.push(b"demo-");
    field.push(b"123456!");
    assert_eq!(field.finish(), Some(Hit { rule: 0, start: 0, end: 11 }));
    Ok(())
}
```

`push` can return a final hit early. Call `finish` at end of input before allowing the field. A hit reports the earliest start and the exclusive end in bytes from the start of that field. If multiple rules start at the same offset, declaration order decides the result. Regex rules precede proximity rules. Chunk boundaries do not affect the result.

## Policy limits

| Property | Behavior |
| --- | --- |
| Input | Arbitrary bytes, including invalid UTF-8. The scanner stages up to 16 KiB of input per active field. |
| Regex | Case-insensitive ASCII by default. Patterns must consume 1 to 1,024 bytes. The supported assertions are ASCII word boundaries and their negation. |
| Keyword pair | Two whole ASCII words in either order. The gap counts intervening bytes, including punctuation and newlines. |
| Policy | Up to 128 rules. Each regex source can contain at most 4,096 bytes. Unsupported expressions fail at policy construction. |

## Use with LiteLLM

The Python wheel includes the Rust scanner and a LiteLLM pre-call adapter. Install the wheel in the proxy's Python environment. For each plain Chat Completions message, the adapter scans the decoded content as UTF-8 before the provider call. Place it after any hook that rewrites text. Tool calls, multipart content, other API routes, response streaming, and state across turns are outside this integration's inspection scope.

Download the private wheels with an authenticated GitHub CLI. The following commands select the wheel for the current platform and install the tested proxy version in the current Python environment.

```sh
gh release download v0.1.1 -R anencore94/stream-dlp -p '*.whl' -D ./stream-dlp-wheels
python -m pip install --no-index --find-links ./stream-dlp-wheels 'stream-dlp==0.1.1'
python -m pip install 'litellm[proxy]==1.109.1'
```

See the [release assets](https://github.com/anencore94/stream-dlp/releases/tag/v0.1.1) and [LiteLLM setup and policy example](https://github.com/anencore94/stream-dlp/tree/v0.1.1/integration).

## Performance and verification

The checked-in benchmark uses a single live LiteLLM worker with randomized no-op, per-rule and combined-matcher arms. For 64 KiB of synthetic text with no keyword candidates and 64 rules, median incremental hook time was 475 µs with per-rule scans and 19 µs with a combined search. Both backends use Rust. Candidate density and proximity distance affect the result.

Rust 1.85 or newer is required for the core. Run `cargo test --locked --release -p stream-dlp` for byte-boundary and rule-priority checks. From a clean checkout, `scripts/check-crate.sh` also runs Clippy, builds the API docs, dry-runs packaging, and tests the extracted release archive. The repository also contains the [benchmark commands](https://github.com/anencore94/stream-dlp/blob/v0.1.1/benchmarks/README.md) and [raw measurements](https://github.com/anencore94/stream-dlp/tree/v0.1.1/benchmarks/results).
