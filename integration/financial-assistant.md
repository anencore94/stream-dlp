# Korean financial assistant hook scenarios

A customer support application submits a legacy prompt to a Korean translation service. An agent can also send a transcript containing escaped tool arguments and file contents. An older deployment accepts a different token budget field. Occasionally a deployment returns HTTP 200 with text that fails the translation policy.

The [example code](fixtures/finance_hooks.py) uses fictional identifiers and two short phrases. Its purpose is to exercise the boundaries between callbacks. It contains no production traces or customer data. All inference and telemetry destinations in the tests are local or mocked.

## Run the same checks as CI

Use Python 3.10+ in a virtual environment with Rust available. From the checkout root run the following commands.

```sh
python -m pip install --config-settings=maturin.build-args=--locked './bindings/python[gateway]'
python -E -s integration/test_finance_hooks.py -v
```

The [feature workflow](../.github/workflows/scenarios.yml) runs this suite on pull requests and pushes to main. Look for **Replay Korean financial assistant hooks on Chat and Responses** and the summary table. The installed-package suite also runs an [actual LiteLLM Chat proxy](test_gateway.py) with a counting mock provider. To run that case separately, use the same environment.

```sh
python -m pip install 'litellm[proxy]==1.113.0'
python -E -s integration/test_gateway.py GatewayWireTests.test_legacy_financial_client_before_litellm -v
```

## Who reads and changes what

| Scenario | Reads | Writes or decision | Where it runs |
|---|---|---|---|
| Client and deployment compatibility | Legacy prompt, budget, configured protocol and deployment profile | Replace aliases with one message or input and the correct budget key. Reject ambiguous fields. | Python request rewrite before final StreamRedact validation |
| Request privacy | Decoded messages, tool arguments and results | Mask one exact fictional account format in legacy prompts. Block restricted text remaining in the final request. | Rust comparison view and scanner |
| Translation quality | HTTP status and complete decoded output | Preserve, strip, block or cool down one target and try the next | Example application after a model attempt |
| Trace continuity | One trusted trace ID | Project the same ID onto each attempt as `x-example-trace` | Example application and mock HTTP adapter |
| Audit delivery | Attempt count, final outcome and validated trace ID | Queue one metadata-only event per logical call, drain to an HTTP test sink | Example application outside the request path |

This table can guide a migration to a hook interface that declares read and write fields. It describes these fixtures. It does not imply that LiteLLM exposes a particular callback contract. The standalone proxy strips client routing and tracing headers. Its [optional Chat guard](local-agents.md) supports buffered output checks and one quality retry. The example host also demonstrates stripping, trace mapping and audit delivery.

## Request checks

A legacy request can look like this.

```json
{"model":"demo","prompt":"환율 안내 / 모의계좌:000-123-4567","budget":72,"temperature":0.2}
```

The older Chat profile receives the following shape.

```json
{"model":"demo","messages":[{"role":"user","content":"환율 안내 / [account]"}],"max_tokens":72,"temperature":0.2}
```

The current Chat example writes `max_completion_tokens`. Responses writes `input` and `max_output_tokens`. The operator chooses the profile at startup. These are synthetic compatibility profiles, with no dependency on a particular inference engine version. Sending both `prompt` and the native text field, conflicting budget keys or an attempted destination override fails closed.

The [HTTP tests](test_finance_hooks.py) send both routes through the installed front proxy. They check the exact downstream body, split a Korean UTF-8 character during upload, then pause before the final digit of a JSON escape. Provider connection, request and byte counters must remain unchanged for a denied request. A subsequent safe call must still work. The independent live LiteLLM case verifies the masked legacy prompt and checks that denials add neither LiteLLM entries nor provider bytes.

The example removes a small set of invisible characters, applies NFKC, and removes whitespace and hyphens **only in a comparison copy**. The Rust matcher scans each decoded field separately. The cases include decomposed Hangul, full-width digits, a zero-width joiner, escaped JSON in tool arguments and results, an explicit transfer instruction and an instruction to ignore safety rules. The near match `송금 안내 ２０２６년` must reach the mock unchanged. Match offsets in the comparison copy cannot be used to redact the original text.

These rules only recognize the illustrated forms. They cannot identify arbitrary account numbers, combine separate request fields, infer intent or detect jailbreaks generally. Removing separators can cause false positives. Validate your own examples and near misses before adapting these rules.

## Response and lifecycle checks

The translation host accepts one fictional `generated_text` field, one Chat-style message or a completed list of decoded text deltas. It checks up to 1,024 parts and 64 KiB of UTF-8 text before returning any text. A final fragment can complete a sensitive value. This example adds buffering latency and does not implement incremental SSE filtering.

For this single Korean translation task, the optional style rule detects two limited Kana ranges. English tickers and percentages can remain. The same text can be entirely legitimate for a different task. The following choices apply only to style violations. Privacy checks run even when the style rule is off.

| Mode | Example result for `오늘テスト 환율` |
|---|---|
| `off` | Return the original text |
| `strip` | Return `오늘 환율` after rechecking the joined text for sensitive data |
| `block` | Reject the reply without selecting another target |
| `fallback` | Suppress the first HTTP 200 result, exclude that target for 30 simulated seconds and try one configured alternative |

The in-memory cooldown and two attempts are example choices. No router or deployment configuration is changed. A privacy failure never prompts a retry. A response rejection protects the caller from that output. The model already received its request.

Tests check a successful fallback, exhaustion, recovery, invalid trace suppression, cancellation and a stalled or failing export. The host enqueues a single outcome in a bounded 64-entry queue, even when a call made two attempts. A full queue or a failed export increments a loss counter. The test applies a shutdown deadline to the async drain. No raw messages, model output, credentials or account values are included. This best-effort example offers no durable delivery guarantee and needs no database or external broker.
