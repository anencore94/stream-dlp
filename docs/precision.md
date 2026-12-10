# Precision controls for coding agents

These controls are available in the development checkout (Rust 0.2.0-dev.5 and Python 0.2.0.dev7). They are opt-in. Existing policies keep their decisions. The identifier optimization selects compatible layouts automatically.

## A file reader sends a log to a model

An agent reads a build log containing numeric order IDs, snippets and tool metadata. Check each result locally. Hold it until the final verdict. Check the assembled transcript again after any rewrite. The same JSON policy works through [gateway policies](../integration/gateways.md) and LiteLLM's `dlp_policy_file`. For inline LiteLLM parameters, also set `dlp_agent_mode: true`.

```json
{
  "dlp_patterns": ["\\b4[0-9]{3}(?:[ -]?[0-9]{4}){3}\\b"],
  "dlp_luhn": [0],
  "dlp_code_files": ["/srv/policy/quota.py"],
  "dlp_code_width": 48,
  "dlp_rename_tokens": 12,
  "dlp_cross_turn": true,
  "dlp_signals": {
    "patterns": ["postal=", "birth=", "role="],
    "groups": [[0, 1]],
    "window": 3
  }
}
```

Use a private, operator-controlled file containing the reference below. Remove both code settings and the file list when using only the other rules. The signal settings require a Chat Completions transcript. Omit both cross-turn settings for Responses or Anthropic Messages.

```python
def estimate_quota(units):
    return units * 137 + 1234567
```

The [live proxy test](../integration/test_agent_wire.py) checks both the pre-call hook and ingress. The mock receives an invalid-checksum near miss once. A valid test number, renamed implementation or prohibited combination adds zero provider connections and zero body bytes. A runtime still needs a pre-execution check to stop a tool call itself.

## Check selected numeric patterns

```python
from stream_dlp_native import Scanner

scanner = Scanner([r"\b4[0-9]{15}\b"], [], luhn=[0])
assert scanner.scan_chunks([b"4111111111111119"]) is None
assert scanner.scan_chunks([b"41111111", b"11111111"]) == (0, 0, 16)
```

In Rust use `Policy::compile_with_luhn(&[r"\b4[0-9]{15}\b"], &[], &[0])`. Indices address regexes only. The selected match must contain 13–19 ASCII digits with only spaces and hyphens allowed as separators. The pattern controls the shape. Use a complete, bounded number pattern. Greediness determines the candidate at a given start. A rejected candidate leaves later matches, overlapping matches and other rules eligible. A checksum does not establish that an account exists. Leave this option off when all card-like strings must be blocked.

## Recognize consistently renamed source

```python
from stream_dlp_native import CodeIndex, RenameIndex, Scanner
from stream_dlp_adapter.agent import AgentPolicy

sources = [b"def estimate_quota(units): return units * 137 + 1234567"]
policy = AgentPolicy(Scanner([], []), code_index=CodeIndex(sources, width=48),
                     rename_index=RenameIndex(sources, tokens=12))
assert policy.inspect_tool_result("def cost(n): return n * 137 + 1234567")
assert not policy.inspect_tool_result("def cost(n): return m * 137 + 1234567")
```

```rust
use std::sync::Arc;
use stream_dlp::RenameIndex;

let source = b"def estimate_quota(units): return units * 137 + 1234567";
let index = Arc::new(RenameIndex::compile(&[source], 12).unwrap());
let mut field = index.scan();
field.push(b"def cost(n): return ");
field.push(b"n * 137 + 1234567");
assert_eq!(field.finish().unwrap().rule, 0);
```

Each window encodes the distance to the previous occurrence of each name. This preserves name equality and requires at least one repeated name. A word is a run of ASCII letters, digits and underscores. Numeric-leading runs, [selected keywords](../src/renames.rs) and other non-whitespace bytes retain their exact values. A final word may be incomplete until `finish()`. Offsets refer to the original bytes. Each scan holds one bounded window and a partial word.

Choose 12–128 tokens, with 24 as the Python constructor default. Each reference must supply a full usable window. Maximum reference size is 1 MiB in aggregate, with up to 2,097,152 symbols in unique window keys. Words over 128 bytes reject a reference and interrupt an input window. ASCII whitespace separates tokens. Comments and quoted strings receive the same treatment as code. This heuristic can match independent code with the same structure and miss edits to constants, operators or token order. Keep the exact index and evaluate boilerplate before enabling the additional scan.

## Combine signals within a limited history

```python
from stream_dlp_adapter.sessions import SessionGuard, SignalPolicy
from stream_dlp_native import Scanner

signals = SignalPolicy(["postal=", "birth=", "role="], groups=[[0, 1]], window=3)
guard = SessionGuard(Scanner([], []), signal_policy=signals)
assert not guard.inspect("tenant", "chat", 0, b"postal=A")
assert not guard.inspect("tenant", "chat", 1, b"role=QA")
assert guard.inspect("tenant", "chat", 2, b"birth=2000")
guard.close("tenant", "chat")
```

A group requires every listed index. Any complete group denies the field. Use `threshold` instead of `groups` for a count of distinct signals. At most 32 patterns and 32 groups are supported. The window counts the proposed field and up to 4,095 previously accepted fields. A repeat refreshes its signal. Denials and retries do not age or add signals. Omitting the window keeps signals for the session lifetime. Existing `signals=..., threshold=...` callers keep their original behavior.

A signal is evaluated on each raw decoded field independently. Signal state contains lifetimes only. The separate split-pattern scanner still retains a sensitive suffix. A Chat gateway replays submitted user and tool text within one request. A single stateless tool hook has no cross-request history. Use a trusted [SessionGuard](../integration/turns.md) at that boundary. Enforce exceptions as denials. Already delivered fragments cannot be recalled. These rules detect a selected combination of markers, with no claim of entity resolution or statistical anonymity.

[Python tests](../integration/test_precision.py) · [Rust checksum tests](../tests/precision.rs) · [Rust token tests](../tests/renames.rs) · [Cost and coverage](../benchmarks/peers/precision.md)
