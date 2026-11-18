# Stream DLP

Stream DLP helps an application decide whether it can send a field to an external service. It scans byte chunks for bounded regular expressions and nearby keywords. Compile a policy once, share it across requests, and open a new scan for each field.

## Project goals

- **Inspect data as it arrives.** Keep a bounded amount of input per active field. Splitting the same bytes differently must produce the same rule and byte range. A final hit lets the caller stop reading early.
- **Run the same policy in Rust and Python.** Applications own their rules and can keep them private. The Rust core works directly on field bytes. Python callers can reuse it inside an existing callback. LiteLLM is the first integration where we test whether a blocked request reaches a provider.
- **Make the cost of enforcement measurable.** Track throughput, latency, CPU per field and peak process memory as input length, rule complexity and concurrency change. Measure the Rust scan, Python call, gateway hook and HTTP round trip separately so an adopter can budget for the path they use.

## Out of scope

Applications own authentication, routing, policy authoring and the decision to release or retain a request. Migrating an organization's proprietary callbacks, operating a hosted inspection service and certifying regulatory compliance are outside this project. A clear scan means that the configured rules found no match in the inspected field.

The current enforcement surface in LiteLLM is outbound, plain-text Chat Completions message content. Response/SSE filtering, redaction, images and audio are outside this roadmap. The released pre-call adapter scans decoded strings after request parsing. The source build also supports inspection while a Chat Completions body arrives. Code fingerprints, cross-turn signals and selective escalation are research proposals below.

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

Install the LiteLLM extra into the proxy environment.

```sh
python -m pip install 'stream-dlp[litellm]==0.1.3'
```

Configure `stream_dlp_adapter.litellm.StreamDlp` with `mode: pre_call` and `default_on: true`. The [Python package guide](bindings/python/README.md) includes a complete proxy configuration and a request to verify blocking.

The [streaming ingress](integration/README.md#inspect-chat-completions-during-upload) decodes JSON message text inside the Rust binding as ASGI receives each chunk. It holds the request until the final verdict. The public PyPI version is 0.1.3. The 0.1.4rc1 candidate adds the ingress, optional limits for upload size and concurrency, and a shared policy file for the ingress and pre-call hook. See the [package guide](bindings/python/README.md) to start a gateway or [install and verify the candidate without a checkout](integration/README.md#verify-a-candidate-without-a-checkout).

## Performance and verification

The checked-in benchmark uses a single live LiteLLM worker with randomized no-op, per-rule and combined-matcher arms. For 64 KiB of synthetic text with no keyword candidates and 64 rules, median incremental hook time was 475 µs with per-rule scans and 19 µs with a combined search. Both backends use Rust. Candidate density and proximity distance affect the result.

Rust 1.85 or newer is required for the core. Run `cargo test --locked --release -p stream-dlp` for byte-boundary and rule-priority checks. The repository includes the [benchmark commands](benchmarks/README.md) and [raw measurements](benchmarks/results/README.md), including the cost of Python `push()` at different chunk sizes.

## Feature acceptance

**Every new or changed feature must include a documented usage scenario and a passing automated test derived from that scenario, in the same change.** Put the scenario in this README or the relevant feature guide. Describe who calls the feature, the input and policy, and the outcome the caller can observe. Link the scenario to its test. A feature is complete when someone else can reproduce that outcome through the supported API or integration.

| Usage scenario | Expected outcome | Executable test |
| --- | --- | --- |
| A Rust service receives a demo identifier split between two buffers, or the near miss `DEMO-123456x`. | Every split of the identifier gives the same rule and byte range. The near miss stays clear. | [`every_single_split_and_bytewise_agree`](tests/chunks.rs) |
| A policy specifies the words `account` and `transfer` with a three-byte gap. The field contains `transfer / account` in reverse order or the near miss `accounting transfer`. | The reversed pair matches bytes `[0, 18)`. A word embedded in `accounting` stays clear. | [`every_single_split_and_bytewise_agree`](tests/chunks.rs) |
| Several rules can match near a scanner-window boundary. | The earliest start wins, then declaration order. The combined matcher and reference matcher return the same rule and offsets. | [`combined_matcher_preserves_reference_rule_order_and_offsets`](tests/chunks.rs) |
| An operator loads a policy containing `a+`, which has no finite maximum match width. | Policy compilation returns an error before the scanner accepts traffic. | [`invalid_streaming_rules_are_rejected`](tests/chunks.rs) |
| A Python caller scans a field in a batch or feeds the same chunks as they arrive. One chunk contains `prefix demo-` and the next contains `123456!`. | Both paths return `(0, 7, 18)`. Independent fields start their offsets at zero. | [`test_pinned_hits_across_chunks_and_byte_offsets` and `test_interleaved_sessions_own_policy_and_offsets`](integration/test_stream.py) |
| A LiteLLM operator enables the pre-call guardrail. A client sends clean text, a configured regex or proximity match, or an unsupported multipart message. | Clean text returns HTTP 200 and makes one mock provider POST. Each denied request returns HTTP 400 and makes zero POSTs. | [`check_requests` in the live proxy verifier](integration/verify_wheel.py) |
| A client sends an escaped Chat Completions message one byte at a time, or divides the same UTF-8 at other boundaries. | Native decisions agree with the decoded Python policy. Ambiguous envelopes use that policy before admission. | [Decoder parity](integration/test_chat_decoder.py) and [fallback and replay](integration/test_ingress_asgi.py) |
| A client pauses halfway through a restricted identifier at the end of a long upload, then completes it or disconnects. A trusted rewrite can also add or remove that identifier. | The late hit and disconnect deliver zero body bytes to the provider. A clean control reaches it. A rewrite gets a fresh decision on the serialized result. | [Live LiteLLM and provider-byte tests](integration/test_chat_ingress.py) |
| Eight clients upload 1 MiB Chat Completions requests. Seven are clean and the final client's match ends in its last chunk. | The clean requests reach the provider. Completing the blocked upload adds zero connections and zero provider body bytes at each tested spool threshold. | [Concurrent provider-byte test](integration/test_chat_ingress.py) · [Spool boundary test](integration/test_ingress_asgi.py) |
| A gateway loads a named policy once at startup from the same YAML as its pre-call hook. | Custom rules agree on hit and near miss. A missing, ambiguous or inactive policy raises a configuration error. | [Config tests](integration/test_litellm_config.py) |
| A client exceeds the configured body cap in its final chunk, or arrives while the last upload slot is occupied. | The gateway returns HTTP 413 or 429 with zero provider body bytes. A later allowed request reaches the provider after the slot releases. | [Admission and cleanup tests](integration/test_ingress_asgi.py) · [Live byte counts](integration/test_chat_ingress.py) |

For new detectors, include a positive example and a plausible near miss. For a streaming change, vary the chunk split. For an enforcement change, assert the downstream side effect. A performance claim also needs a reproducible workload and a comparison using the same inputs. Record the scenario, test name, command and observed result when submitting or reviewing a change.

Add new cases to a suite run by the command below, or extend the command to include the new suite. The [GitHub Actions workflow](.github/workflows/scenarios.yml) runs it on pull requests and on pushes to `main`. Reviewers check that each test actually exercises the documented scenario.

To run it locally, put Rust and Python 3.12 on your PATH. Set `STREAM_DLP_TEST_PYTHON` to select a Python 3.12 executable at a different path. The runner installs the local Python package in a temporary environment and starts a loopback proxy and mock provider.

```sh
./scripts/check-scenarios.sh
```

## Roadmap

Phases 1 and 2 are released. Phase 3 is in Python release candidate 0.1.4rc1. Phases 4–6 are research proposals. Research phases evaluate signals on labeled data. The application decides which signals warrant a block or further inspection.

| Phase and status | Use case | Completion evidence |
| --- | --- | --- |
| **1. Single-field inspection · released** | A Rust service or Python callback checks a field for bounded patterns and nearby words. A LiteLLM operator enables the same rules before provider egress. | Rust `0.1.1` and Python `0.1.2` install from public registries. Split-match tests pass and the installed PyPI adapter has demonstrated one provider call on allow and zero on deny. |
| **2. Incremental Python API · released** | A Python producer feeds one field to `push()` as bytes arrive and calls `finish()` before allowing it. | [PyPI 0.1.3](https://pypi.org/project/stream-dlp/0.1.3/) passed seven streaming API tests on both macOS arm64 and Linux x86_64. Each live LiteLLM proxy forwarded the allowed request once and made zero provider POSTs for all five denied requests. [Verification run](https://github.com/anencore94/stream-dlp/actions/runs/44346823090) |
| **3. Streaming Chat Completions · release candidate** | An ASGI gateway scans decoded message content during upload and releases allowed bytes to LiteLLM. | Chunk and escape parity, final-text rewrites, last-chunk denial and the clean control run against a live proxy. [Use and verification](integration/README.md#inspect-chat-completions-during-upload) · [Latency and memory results](benchmarks/results/README.md#chat-completions-request-ingestion) |
| **4. Local code fingerprints · research** | An operator builds a local index to recognize excerpts of protected source after small formatting edits. | On labeled synthetic excerpts and unrelated boilerplate, compare a fingerprint prototype with exact matching. Report precision, recall, scan latency and index memory before choosing an algorithm or adding a public API. |
| **5. Cross-turn signals · research** | Two individually allowed turns combine to match a caller-defined sensitive-data policy in one session. | Compare bounded session summaries against a full-transcript reference. Exercise different tenants, expiry, evictions and retried turns. Report missed detections, false positives and bytes of state per session. |
| **6. Selective escalation · research** | A caller sends an uncertain case to its own heavier checker and holds the outbound request until a verdict arrives. | Compare with running that checker on every case. Measure missed detections, escalation rate, tail latency and cost. Exercise timeouts and verify the configured fallback through provider-call counts. |
