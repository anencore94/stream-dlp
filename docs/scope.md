# What Stream DLP protects

Stream DLP helps a team decide which bytes a coding agent may send to a tool or model. The first use case is accidental disclosure of identifiers and copied source. A match has a deterministic reason and can be tested with synthetic data on the operator's host. A clean result means none of the configured rules matched the inspected fields.

## Choose the enforcement point

| Who owns the boundary? | Integration and use | Important limit |
| --- | --- | --- |
| Rust application | [`Policy` and `CodeIndex`](../README.md#protect-an-excerpt-in-rust) for field bytes and approved references | Decode the protocol first. Start a fresh scan for each field. |
| Go developer with a C toolchain | [Native Rust via cgo](go-native.md) with the same Bifrost and kagent interfaces | Trusted in-process execution. Match the archive to your platform and close the engine on shutdown. |
| Go or JavaScript developer | [Embedded WebAssembly](go-wasm.md) for fields, Bifrost Chat clients and kagent Go models | Enforce before dispatch and hold all bytes. One field per scan, with no cross-turn state. |
| Python agent | [`AgentPolicy`](../bindings/python/README.md#guard-a-tool-call-and-its-result) before dispatch and before adding the result to context | Host code must honor the verdict after every rewrite. |
| Operator of an MCP tool | [`McpGuard`](../integration/agent-egress.md#wrap-the-tool-service) before execution and before releasing a result | The service is inside the trust boundary. A blocked result cannot undo side effects. |
| LiteLLM operator | [`StreamDlp` pre-call hook](../integration/gateways.md#litellm-in-process) in the existing proxy | Lower integration overhead. Only sees the parsed request at its position in the hook chain. |
| LiteLLM or Bifrost client team | [`stream-dlp-gateway`](../integration/gateways.md) exposes one authenticated route for Chat Completions, Responses or Anthropic Messages | Adds a network hop. Later gateway edits need their own checks. Restrict direct backend access. |
| kagent operator | [ModelConfig and RemoteMCPServer](../integration/kagent.yaml) target guarded origins | The Go model client and MCP SDK are tested locally. A complete cluster rollout is pending. |
| Agent Substrate operator | [EgressPolicy and optional Envoy processor](../integration/agent-egress.md#add-the-optional-substrate-header-processor) | The experimental callback receives HTTP headers, path and verified identity. Bodies require application enforcement. |

Applications can combine these checks. For example, a pre-dispatch check prevents sending a private argument to a remote file search tool. A model gateway only sees that tool call if it appears later in chat history. Keeping both boundaries closes different gaps.

## When another control fits better

| Option | Strong fit | Reason to add Stream DLP |
| --- | --- | --- |
| [LiteLLM Content Filter](https://docs.litellm.ai/docs/proxy/guardrails/litellm_content_filter) | Built-in patterns, keywords and filtering on a LiteLLM deployment | Share deterministic rules with Rust and Python callers, handle tool boundaries and match indexed source excerpts. |
| [Bifrost Enterprise Custom Regex](https://docs.getbifrost.ai/enterprise/guardrails/custom-regex) | In-process RE2-compatible regex checks on requests and responses | Keep an operator-owned policy across gateway products or add local source matching. The standalone service has an extra HTTP cost. |
| [Presidio Analyzer](https://presidio.dataprivacystack.org/analyzer/) | Recognizers, NLP and contextual PII detection | Run bounded checks for specific known patterns and excerpts. Evaluate a separate recognizer when entity context matters. |
| [Agent Substrate egress policy](https://github.com/agent-substrate/substrate/blob/v1.0.1/docs/guides/egress-traffic.md) | Constrain which network destinations the Actor can reach | Check sensitive data sent to destinations that the platform has already approved. |
| [Pipelock](https://github.com/pipelab-org/pipelock/blob/v3.8.0/docs/scan-api.md) | A standalone policy service with session-aware scanning | Embed checks in a local agent that already controls tool dispatch. Both paths detected the completing fragment in the synthetic replay. |
| [Siphon](https://github.com/oxide11/dlpscan-rs/tree/7122cf28052d0a6603f8a0cbcfbd0365c21fe2f3) and [Ark Core](https://crates.io/crates/patronus-ark-core/0.1.20) | Ready-made detectors and richer findings | Run a narrow private policy over incremental field bytes when the caller only needs the first match. Test which built-in recognizers you would give up. |
| A small custom callback | A few rules, one process, or organization-specific semantics | Use the scanner when maintaining several adapters, checking chunk boundaries or combining many rules becomes costly. Benchmark the existing callback first. |

The [reproducible comparison](../benchmarks/peers/README.md) measures selected scanner calls and loopback services. A shared rule controls what should match on the fixture. The work to produce a full report, evaluate defaults or encode an HTTP response differs. A plain precompiled RegexSet also covers the complete-field case. Choose it when boolean regex matching is sufficient.

## What a rule can miss

- [Built-in presets](presets.md) recognize specific vendor key formats and Korean personal data formats. Unknown formats, generic passwords and high-entropy strings without a prefix are not covered.
- Regexes require bounded width. Limits include 128 rules, 1,024 matched bytes and ASCII word boundaries. Keyword distance counts bytes. There is no universal language-aware tokenizer.
- The source index removes ASCII whitespace, then compares contiguous windows. Whitespace inside strings also disappears. Short excerpts, substitutions, renames and alternate encodings can evade a match. Boilerplate can trigger one. Choose distinctive references and test near misses.
- Agent mode examines text messages, function definitions, names, call IDs, arguments and text results. JSON traversal checks each key, string and decoded number separately. Numbers use the Python value's string representation, which may differ from the input token. Numeric generation controls are separate from tool data. Arbitrary nested encodings and binary uploads are outside this guarantee. Fields are independent by default. [Optional history checks](../integration/turns.md) combine selected fields or host-supplied turns.
- Agent mode holds and parses a full request before releasing it. The Rust field scanner processes incremental chunks. Size the dedicated front proxy for buffered bodies, decoded objects and concurrent requests. The separate Chat ASGI middleware may also spool to disk. See [measured costs](../benchmarks/admission.md).
- Arbitrary output transformations, built-in redaction, semantic source equivalence, general prompt-injection detection, tenant identity management, sandboxing and compliance certification are outside current scope. The [optional output guard](../integration/local-agents.md) inspects single-choice Chat text, including SSE, and waits for the final verdict before release. Other response types pass through on default routes. Use a [trusted Python rewrite](private-hooks.md) for application-specific edits. Keep every unguarded route isolated.

## Release criteria and roadmap

1. **Current preview.** Keep the [gateway](../integration/gateways.md), [agent](../integration/agent-egress.md) and local runtime scenarios reproducible. A denied request must never increase downstream bytes in the relevant test. A clean positive control must reach the intended target.
2. **Next deployment work.** Verify kagent and Substrate admission, TLS identity and rotation, effective grants and bypass prevention in an isolated cluster. Test real traffic mixes, multi-file sessions, false positives and missed edits. Set service budgets for p95/p99, CPU, RSS and concurrency with the [benchmark suite](../benchmarks/SCORECARD.md).
3. **Protocol preview.** [Responses and Anthropic Messages](protocols.md) cover text and client tools. Extend the supported shapes only with explicit input mapping, byte limits, malformed input tests, escaped arguments, cancellation and independent downstream counters. Require cross-platform wheel verification before publishing.
4. **Agent preview.** [Pre-tool hooks](../integration/tool-hooks.md) and [session state](../integration/turns.md) have isolated tests. Measure misses and false positives on operational data, exercise restart and routing policies, and review suffix retention. Selective escalation remains research.

## Adoption checklist

Start with a local allow case, a real policy match and a near miss. Include representative tool outputs and payload sizes. Measure overhead at the actual boundary. Keep provider keys and protected references out of the agent environment. Verify that gateway startup failures, stale rules, alternate routes and client retries cannot create an uninspected path. Record counts and timing without storing raw prompts, tokens or excerpts. Repeat both allow and deny probes after any change to the hook order, model route, policy or credentials.
