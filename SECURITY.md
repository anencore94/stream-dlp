# Security policy

StreamRedact is a security control. A way to get protected data past a configured rule is a vulnerability, even when the input is unusual.

## Report a vulnerability

Do not open a public issue or pull request. While the repository is private, contact the maintainer through their GitHub profile and ask for a private channel; once it is public, use GitHub's private vulnerability reporting (Security → Report a vulnerability). Include the version or commit, the integration (Rust, Python, LiteLLM, gateway, Go, tool hook), a minimal policy and input that reproduce the problem, and the expected and observed verdict. Use synthetic values, not real secrets.

Expect an acknowledgement within five working days. Fixes are released as a patch version with a changelog entry that credits the reporter unless they prefer otherwise.

## In scope

- A configured rule fails to match because of chunk boundaries, JSON escaping, encoding handled by the integration, or the order of hooks the project documents.
- A denied request adds provider bytes or connections, or a denied streamed reply releases any part of the match.
- Matched bytes appear in logs, error messages, CLI output or hook output.
- A crash, hang or unbounded memory use on attacker-controlled input to a documented interface.
- A guardrail that fails open when its policy fails to load where the documentation says it fails closed.

## Out of scope

Formats that no configured rule describes, semantic paraphrases of protected code, content an integration documents as unsupported (for example images), and bypass routes that the deployment leaves open. The [threat model](docs/threat-model.md) lists these boundaries.

## Supported versions

| Version | Supported |
| --- | --- |
| 0.2.x | Yes |
| 0.1.x | Critical fixes only, until 0.2.0 is published on PyPI and crates.io |
