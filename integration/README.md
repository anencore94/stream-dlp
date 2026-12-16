# Gateway integrations

Start with the [LiteLLM and Bifrost guide](gateways.md) to run the same JSON rules in the LiteLLM pre-call hook or in a standalone authenticated front proxy. The guide includes an allow/deny probe and tests with local mock providers.

## Install StreamRedact in LiteLLM

For a kagent Actor, see [guarded model and MCP services with Agent Substrate](agent-egress.md). These adapters require a build from this checkout.

The wheel includes the native scanner and the optional LiteLLM `pre_call` adapter. For the scanner alone, install the matching wheel without extras. An ABI3 wheel supports CPython 3.10+ on its tagged platform.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install 'streamredact[litellm]==0.1.3'
```

For a local wheel, replace `streamredact[litellm]==0.1.3` with `/path/to/streamredact-0.1.3-cp310-abi3-PLATFORM.whl[litellm]`.

To build the wheel from this workspace, use Rust stable and run the following from its root.

```sh
python -m pip install 'maturin==1.16.0'
RUSTFLAGS="--remap-path-prefix=$HOME=/build/home --remap-path-prefix=$PWD=/build/streamredact" \
maturin build --manifest-path bindings/python/Cargo.toml --release --locked --out dist
```

The wheel includes the checked-in project, dependency and Rust standard library notices. When changing the lockfile or Rust toolchain, refresh the notices with the same toolchain selected for the wheel build.

```sh
rustup component add rust-docs
python bindings/python/generate_licenses.py
```

Use [litellm.example.yaml](litellm.example.yaml) as a starting configuration. Set `LITELLM_MASTER_KEY` and `OPENAI_API_KEY` in the proxy environment or configure your own provider. Start the proxy with `litellm --config /path/to/litellm.example.yaml`. Configure your rule set through `dlp_patterns` and `dlp_proximity`. Each proximity row is `[first keyword, second keyword, maximum gap in bytes]`. The example patterns are for demonstrating configuration.

By default the adapter scans UTF-8 encoded string content from plain-text Chat Completions messages. It rejects unsupported message shapes and known extra payload fields such as tools, structured response schemas and prediction data. Input extraction is limited to the listed surface. Verify that your proxy loads the guardrail and that blocked requests never reach the provider in your deployment configuration. LiteLLM can skip a guardrail that fails to initialize, so include a deny case in your deployment check. Changes made by later callbacks require an egress check after those modifications.

## Coding agent transcripts

The development build adds an opt-in policy for coding agents that send function calls and tool outputs to a model. From the repository root, install `python -m pip install './bindings/python[litellm]' 'litellm[proxy]==1.113.0'` in a virtual environment. Replace the guardrail section of the example config with the following block. Set the absolute file path to a local source file with at least 64 non-whitespace bytes, or omit both code options for regex and proximity checks alone.

```yaml
guardrails:
  - guardrail_name: streamredact
    litellm_params:
      guardrail: streamredact_adapter.litellm.StreamRedact
      mode: pre_call
      default_on: true
      dlp_agent_mode: true
      dlp_patterns: ['\bDEMO-[0-9]{6}\b']
      dlp_proximity: [[account, transfer, 12]]
      dlp_code_files: [/srv/policy/protected.py]
      dlp_code_width: 64
```

Use the [ASGI launcher below](#inspect-chat-completions-during-upload) with this configuration. The loader returns an `AgentPolicy` for agent mode. Both guards snapshot the local files and rules at startup. Restart both after changes. Set `dlp_patterns: []` and `dlp_proximity: []` to use just the code index. Keep the hook after any callback that edits provider-bound text.

The agent mode holds and parses the full UTF-8 request before the downstream app runs. The incremental Rust decoder below covers the default plain-text mode. Agent mode validates the message roles, text content, function definitions and schemas, selected tool, call IDs, names, raw arguments and decoded argument strings, and text results. JSON containers in tool results receive a second check of decoded string values and keys. The policy rejects duplicate keys in the held envelope, malformed arguments, non-finite JSON numbers and unsupported shapes. Nested tool data has a 32-level traversal limit. Separate fields never form one match. Routing metadata, tool execution itself and unsubmitted local files are outside this gateway check. To prevent a remote tool call, [check the arguments in the runtime first](../bindings/python/README.md#guard-a-tool-call-and-its-result).

The [live agent scenario](test_agent_wire.py) submits a synthetic `read_file` transcript through LiteLLM. A clean file reaches the provider. A rule hit in a definition, escaped argument or result returns HTTP 400. A protected excerpt completed in the last chunk adds zero provider connections and bytes with memory and disk spooling. A later callback that introduces a match is blocked by the final pre-call guard. [Settings tests](test_litellm_config.py) · [Agent API tests](test_agent.py)

## Verify a release from PyPI

Run this from the repository root on macOS arm64 or Linux x86_64 with CPython 3.12. The script creates a fresh environment outside the checkout, installs the platform wheel by name from PyPI and checks its URL and SHA-256 against the release metadata. It runs the batch/stream parity suite, then starts a real LiteLLM proxy and checks the provider POST count for each request.

```sh
./scripts/check-pypi-release.sh 0.1.3
```

The [release verification workflow](../.github/workflows/verify-pypi.yml) runs this command on both platforms. Select the release tag when running it manually.

To verify a local wheel, install it in a fresh environment outside the source checkout and omit `--pip-report`.

```sh
python /path/to/streamredact/integration/verify_wheel.py
```

The verifier requires the scanner, adapter and LiteLLM to resolve under the active environment's installation prefix. It launches one proxy with a temporary config, a generated master key and a loopback-only mock provider. It expects a clean request to reach the mock once, and matcher blocks and unsupported input to reach it zero times. The synthetic checks require no provider account or credentials.

### PyPI 0.1.3 results

Both runners used LiteLLM 1.110.0. The seven streaming API tests compared rule indexes and byte offsets across chunk boundaries and exercised session behavior. In each proxy, the regex and proximity policies blocked their matching text. Multipart content, tools and a response schema exercised three unsupported inputs. All five denials returned HTTP 400.

| Public wheel test | CPython | Streaming tests | Provider POSTs for clean text (HTTP 200) | Provider POSTs for each denial (HTTP 400) |
| --- | --- | --- | --- | --- |
| [macOS 15.8.2 arm64](https://github.com/anencore94/streamredact/actions/runs/44346823090/job/134951345980) | 3.12.10 | 7/7 | 1 | 0 |
| [Ubuntu 24.04 x86_64](https://github.com/anencore94/streamredact/actions/runs/44346823090/job/134951345401) | 3.12.16 | 7/7 | 1 | 0 |

## Inspect Chat Completions during upload

The 0.1.4rc1 candidate includes `ChatDlpIngress` for ASGI gateways. It inspects the body of `POST /v1/chat/completions` and `POST /chat/completions`. Each message gets an independent scanner. The Rust decoder sends ordinary UTF-8 spans and decoded JSON escapes to the scanner while the content string is still open. A match stays provisional until the whole JSON envelope has arrived. For example, a later duplicate key can replace the value that matched.

Install the candidate from its wheel in a fresh virtual environment (`python -m pip install --find-links ./wheels 'streamredact[litellm]==0.1.4rc1'`), or build it from the repository root with a Rust toolchain.

```sh
python -m pip install './bindings/python[litellm]'
```

Save the following as `gateway.py`. `load_litellm_scanner` selects the named `StreamRedact` guardrail, checks it is a default-on pre-call hook, and compiles the same patterns and keyword pairs that LiteLLM uses. Supply a single resolved YAML file with literal rule definitions. The loader takes a snapshot at startup. Restart the gateway and proxy to pick up edited rules.

```python
import os
from litellm.proxy.proxy_server import app as proxy
from streamredact_adapter.ingress import ChatDlpIngress
from streamredact_adapter.litellm import load_litellm_scanner

policy = load_litellm_scanner(os.environ["CONFIG_FILE_PATH"])
app = ChatDlpIngress(proxy, policy, max_body_bytes=4 * 1024 * 1024, max_in_flight=8)
```

Start it with the example LiteLLM config and its usual provider and master-key settings.

```sh
CONFIG_FILE_PATH="$PWD/integration/litellm.example.yaml" python -m uvicorn gateway:app
```

**What gets inspected.** The incremental grammar supports string message content and roles, the model name, a boolean `stream`, and numeric generation controls including `temperature`, `top_p`, `max_tokens`, `max_completion_tokens`, `seed`, `n`, `frequency_penalty` and `presence_penalty`. Split UTF-8, all JSON string escapes and surrogate pairs decode to the same field bytes. Unsupported syntax for this grammar, duplicate keys and extra fields take a second path. The middleware decodes the held UTF-8 JSON with Python and applies the same `inspect_messages` function as the pre-call adapter. A parsed-policy denial returns HTTP 400. Compressed request bodies receive HTTP 415.

**When data moves.** The middleware delays entry into the downstream ASGI app until the verdict. An allowed, unmodified request replays the original bytes. A disconnection before the end discards the upload. The source build keeps up to 1 MiB (1,048,576 bytes) of the complete JSON request body in the spool per active upload. The first byte over that limit moves the body to a temporary file. JSON syntax and escapes count toward the limit. Once on disk, small fragments are batched in up to 64 KiB of staging memory and larger chunks are written directly. The spool closes when replay finishes or the request exits. Account for temporary space up to the wire body size per in-flight upload, transport buffers, and LiteLLM's own parsed copy on allow. For a gateway with many concurrent uploads and a smaller RAM budget, set `spool_memory_bytes=64 * 1024` explicitly. Budget the in-memory spool per upload and apply upload size and concurrency limits at the ingress that accepts clients. A fallback or rewrite materializes the request in memory.

For the 1 MiB allow-heavy workload, compare HTTP latency and gateway RSS at 1, 4 and 8 concurrent requests in the [spool threshold measurements](../benchmarks/results/README.md#spool-thresholds-and-concurrency).

**Admission limits.** The example limits the received wire body and serialized rewrite to 4 MiB. With a reliable declared length the gate can return HTTP 413 before the first body event. It also checks the cumulative byte count on each receive. The ninth concurrent inspection on this instance returns HTTP 429 immediately. The caller may retry after capacity becomes available. Both limits are optional positive integers and default to unlimited. Slots release on final body handoff, denial, failure, cancellation, or disconnect. A long model response can continue after its upload slot has been released. If multiple worker processes run, each has its own capacity. Trusted rewrites can allocate memory before the result is serialized and size-checked.

**Rewriting text.** Pass a synchronous `rewrite(data) -> dict` to `ChatDlpIngress` to run a trusted transform after upload. The gate serializes the replacement, inspects that snapshot, and forwards it only on allow. A transform that adds a match blocks. A transform that removes it can pass. If the replacement contains a lone Unicode surrogate or a non-finite number, serialization fails and the gate returns HTTP 400 before handoff. Without an in-gate rewrite, a matching original request stops before downstream transforms can run. Keep the final pre-call hook after any later callback that can modify provider-bound text. The live scenario exercises both rewrite directions and a later LiteLLM rewrite.

**Reproduce the checks.** Run `./scripts/check-scenarios.sh` with Rust and CPython 3.12. The decoder suite compares generated envelopes to Python, and the development wire tests run a real LiteLLM 1.113.0 proxy. Its mock counts body bytes while a request is still incomplete. The client pauses before sending the final matching digits. The test checks zero upstream connections and bytes before and after denial, plus a same-size allowed control. [Wire test](test_chat_ingress.py) · [Latency and memory measurements](../benchmarks/results/README.md#chat-completions-request-ingestion)

## Verify a candidate without a checkout

The Python candidate includes a wheel for macOS arm64, a manylinux wheel for Linux x86_64, a source archive and a ZIP with the same synthetic scenarios as CI. Download those four assets and the SHA256SUMS manifest from the [0.1.4rc1 private draft release](https://github.com/anencore94/streamredact/releases/tag/untagged-20ebaba1cb4bf0f9c18f). In the download directory, verify all four checksums with `shasum -a 256 -c SHA256SUMS` on macOS or `sha256sum -c SHA256SUMS` on Linux.

Run the check in a fresh environment. Pip fetches public dependencies. The proxy and the mock provider run on loopback, and the checks supply their own test configuration.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --find-links . --only-binary=streamredact 'streamredact[litellm]==0.1.4rc1' 'litellm[proxy]==1.110.0'
unzip streamredact-checks-0.1.4rc1.zip
./streamredact-checks-0.1.4rc1/scripts/check-installed-scenarios.sh "$PWD/.venv/bin/python"
```

The [candidate build](https://github.com/anencore94/streamredact/actions/runs/44415243394) targets source commit `d290fda`. It exercises the installed wheels on CPython 3.10 and 3.12 with LiteLLM 1.110.0 and rebuilds the source archive on macOS.

Each of the four platform and interpreter combinations passed 35 tests and six additional live pre-call requests. In the last-chunk test, the mock recorded zero connections and zero body bytes for the blocked upload. The allowed control delivered 90,077 bytes. In the eight-upload case, the seven allowed requests delivered 7,340,081 bytes and the final denial added zero. The fixture disables LiteLLM's startup model-list refresh so those connection counts cover client traffic. Size and concurrency denials also left the upstream counters unchanged. The [allowed-traffic benchmarks](../benchmarks/results/README.md#admission-limits-on-allowed-requests) include paired runs with the admission limits enabled and disabled.
