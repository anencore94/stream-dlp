# Threat model

StreamRedact decides whether bytes may leave a boundary: a tool call, a tool result, a model request or a model reply. This page states what it defends against, what it trusts and what it does not cover, so an operator can place other controls around it.

## Assets

Credentials, personal data, internal identifiers and protected source code that an agent can read and might send to a tool or model provider.

## Adversaries and failure modes

| Source | Example | Defense in StreamRedact |
| --- | --- | --- |
| An agent that copies data by mistake | A tool result containing `.env` contents is appended to the next model request. | Tool-result checks, gateway checks and presets. |
| Prompt injection steering an agent | A web page tells the agent to send a key to an attacker's tool. | Pre-dispatch tool-argument checks. The platform's network policy must still restrict destinations. |
| Chunking and encoding tricks | A key split across stream chunks, JSON `\u` escapes or reformatted code. | Split-invariant scanning, JSON decoding before inspection, whitespace-insensitive code index, normalization. Verified by property tests and fuzzing. |
| A provider reply that echoes protected data | The model repeats a card number from its context. | Reply checks (`post_call`), with streams withheld until the verdict. |
| Resource exhaustion | Very large or adversarial input. | Bounded staging per field, bounded rule count and width, byte limits on policies and references. |

## Trust assumptions

- The policy file, reference source files and the hosting process are trusted and not writable by the agent.
- The integration is the only route to the protected destination. Direct provider keys and alternate gateway routes are removed or isolated.
- Hooks that run after StreamRedact and rewrite the request are trusted or checked again.
- Private Rust and Python hooks run in process with full trust.

## Not covered

- Data that matches no configured rule: unknown secret formats, paraphrases, translations, summaries and semantic equivalents of code.
- Encodings the integration does not decode, such as base64 inside a string, compressed or encrypted payloads, images, audio and files.
- Exfiltration through channels that bypass the inspected boundary, such as DNS, a shell command's own network access or a tool with side effects that runs before its result is checked.
- Identity, authorization and destination allowlists. Use the agent sandbox and platform egress policy.

## Failure behavior

Integrations fail closed: malformed input, unsupported fields in strict modes, policy load errors and hook timeouts deny the action. A LiteLLM configuration can skip a guardrail that failed to load, so check startup logs and run an allow probe and a deny probe after every deployment, as described in the [gateway guide](../integration/gateways.md).

## Verification

Changes to the core run the labeled preset tests, randomized properties (fast versus reference matcher, chunked versus whole input) and two fuzz targets in CI. Integrations are covered by live tests that count provider requests and bytes for denied input. See [SECURITY.md](../SECURITY.md) to report a bypass.
