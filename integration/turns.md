# Inspect data split across agent turns

A file reader emits `DEMO-12` and later emits `3456`. Neither fragment alone matches a six-digit identifier. Denying the second upload limits further disclosure. It cannot retract the first upload.

For specific combinations use [SignalPolicy](../docs/precision.md#combine-signals-within-a-limited-history). A host can require postal and birth markers within the last three accepted fields, including the proposal. Unrelated markers and expired observations stay clear. [Replay tests](test_precision.py) cover repeated names, denials and isolation.

## Pick the source of history

| Available input | Interface | Lifecycle |
|---|---|---|
| A Chat transcript on each request | Set `"dlp_cross_turn": true` in the [gateway policy](gateway-policy.json). For inline LiteLLM rules also enable `dlp_agent_mode`. | Replays only the submitted user and tool content in order. No shared session key. |
| One ordered, trusted stream | `scanner.turn_scan()` in Python or `Arc<Policy>::turn_scan()` in Rust | Create one scanner per stream. Drop it on closure. |
| Independent calls with host-owned sequence numbers | `SessionGuard` | Bounded, process-local map with idle expiry, retry checks and optional signal counts. |

The Chat option keeps individual field checks. It then joins user and tool text without delimiters, skipping assistant and system text. User text parts form one field. With normalization or a code index, it also checks a combined comparison field. It can join unrelated strings, miss omitted messages, or miss encoded fragments across nested fields. The option rejects Responses and Anthropic routes. A one-shot tool hook has no shared history.

## Incremental example

```python
from streamredact_native import Scanner
from streamredact_adapter.sessions import SessionGuard

rules = Scanner([r"\bDEMO-[0-9]{6}\b"], [])
guard = SessionGuard(rules, capacity=128, ttl=300)
assert not guard.inspect("tenant-a", "session-1", 0, b"DEMO-12")
assert guard.inspect("tenant-a", "session-1", 1, b"3456")
assert guard.inspect("tenant-a", "session-1", 1, b"3456")  # identical retry
assert not guard.inspect("tenant-b", "session-1", 0, b"3456")
guard.close("tenant-a", "session-1")
```

A host can also pass `signals=["postal=", "birth=", "occupation="], threshold=3` to `SessionGuard`. Three distinct configured patterns across accepted inputs and the proposed field block that field. Repeating one signal sets only one bit. Each signal must match within one field. Up to 32 patterns are supported. These literal examples illustrate a risk rule, without any statistical anonymity guarantee.

```rust
use std::sync::Arc;
use streamredact::Policy;

let policy = Arc::new(Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[]).unwrap());
let mut session = policy.turn_scan();
assert!(!session.inspect(b"DEMO-12"));
assert!(session.inspect(b"3456"));
assert!(session.retained_bytes() <= 12);
```

### Operational limits

- Rust scans each field alone and checks its boundary with the previous accepted suffix. The suffix contains up to the maximum configured match width plus one context byte, at most 1,025 **raw bytes**. Treat it as sensitive. The byte API covers regex and proximity. It does no Unicode normalization or code indexing.
- A rejected field never enters the suffix or signal mask. A new turn still consumes its number. Only an identical retry of the latest number reuses a verdict. The map also holds IDs, a SHA-256 digest of the latest proposed field, sequence, expiry, decision and mask. It does not promise memory zeroization.
- Get tenant, session and monotonically increasing turn numbers from the trusted runtime. Start at zero. Reject on any exception. Missing history, reordered turns, conflicting retries and full capacity must halt dispatch. Expiry is checked on subsequent calls. Active sessions are never evicted for a new one. Close explicitly when done.
- Each guard serializes decisions with one lock and treats acceptance as committed. Coordinate downstream delivery separately. Shard by authenticated session for throughput. Restarts lose local history. Use sticky routing or provide the full transcript when multiple workers handle a session.

[Native parity tests](../tests/turns.rs) compare 1,024 deterministic decisions with full replay. [Python tests](test_turns.py) cover isolation, expiry, retries, signal combination and gateway denial. [Measurements](../benchmarks/agent-runtime.md) compare replay and incremental scanning.
