# Working on StreamRedact

For installation, integration and smoke tests, start with [the agent README](README.agent.md).

Follow [Feature acceptance](README.md#feature-acceptance) for every feature change, including changes made directly on a branch.

- Start with a caller scenario, observable outcome and an automated test through the affected interface. Add or update the implementation, scenario and test together.
- Run the relevant tests and record the command and observed result. Use `./scripts/check-scenarios.sh` to exercise the Rust core, installed Python binding and live LiteLLM pre-call path together.
- When making a performance claim, link the workload, baseline and measurements. When updating the roadmap, distinguish a passing test on `main` from a release verified through a public registry.
