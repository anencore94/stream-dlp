# Use a local Pi agent with StreamRedact

A developer asks Pi to read a file. Pi can read it locally, but the next model call must not upload a restricted result. A separate translation session needs text-only replies checked before anything appears in the terminal. These are two different enforcement points.

| Pi session | Start the proxy with | Observable result |
|---|---|---|
| Coding with the read tool | Default request checks | A safe file reaches the model in the second request. A matching tool result stops that request locally. The model's original tool call passes through. |
| Text only, no tools | Add `--inspect-output` | The gateway inspects decoded assistant text. A match in the last delta withholds the entire reply, including its safe prefix. |
| Text with an approved alternate | Add the quality and fallback options below | A privacy-safe reply that fails the quality rule is suppressed. Only the approved second origin can receive the same verified request. |

For a check **before the file is opened**, add the [Pi extension or Claude Code and Codex pre-tool hooks](tool-hooks.md). For identifiers split over multiple uploads, choose a [history source](turns.md). See the [SSE measurements](../benchmarks/agent-runtime.md) for the cost of holding a reply.

## Run a self-contained check

Use Python 3.10+, Rust, Node 24 and Pi 1.4.0. From the checkout root in a virtual environment, run the following. The subshell installs Pi in a temporary directory. Skip that install and use your existing Pi executable if preferred.

```sh
python -m pip install --config-settings=maturin.build-args=--locked './bindings/python[gateway]'
(
  set -eu
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  npm install --prefix "$tmp" --no-save --ignore-scripts --no-audit --no-fund @earendil-works/pi-coding-agent@1.4.0
  PATH="$tmp/node_modules/.bin:$PATH" python -E -s integration/optional/test_pi.py -v
)
python -I integration/test_unicode_policy.py -v
python -I integration/test_output_guard.py -v
```

The [Pi test](optional/test_pi.py) creates a temporary home, agent profile and working directory, starts two scripted HTTP servers on loopback and runs the real CLI. It uses no model keys, saved sessions, extensions or MCP servers. The read test exposes only Pi's read tool and requests one synthetic file. Pi's offline flag does not prevent model HTTP calls. The fixture points the client and both gateways at loopback.

## Connect one session

In a gateway terminal, set distinct `STREAMREDACT_CLIENT_TOKEN` and `STREAMREDACT_UPSTREAM_TOKEN` secrets. The example expects a LiteLLM alias named `demo`. The [gateway guide](gateways.md) also covers Bifrost. Install the development build above. Start the request-only profile first.

```sh
streamredact-gateway --gateway litellm --base-url http://127.0.0.1:4000 \
  --model demo --policy integration/gateway-policy.json
```

In a separate terminal with only the client token, run from the checkout root. [pi-models.json](pi-models.json) reads that token from the environment. Change the model and port in both places if needed. Keep the gateway credentials out of the agent environment.

```sh
(
  set -eu
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  mkdir "$work/agent"
  cp integration/pi-models.json "$work/agent/models.json"
  printf '%s\n' '{"retry":{"enabled":false}}' > "$work/agent/settings.json"
  cd "$work"
  env -i HOME="$work" PATH="$PATH" PI_CODING_AGENT_DIR="$work/agent" \
    STREAMREDACT_CLIENT_TOKEN="${STREAMREDACT_CLIENT_TOKEN:?set the local client token}" \
    pi --offline --no-extensions --no-mcp --no-context-files --no-skills --no-prompt-templates \
    --no-session --no-approve --no-tools --system-prompt 'Use test data.' \
    --provider guarded --model demo -p 'Summarize a public example.'
)
```

With a real backend this sends an actual request. Repeat with `DEMO-123456` to check denial. Pi sends a list of user text parts. Each part and their concatenation are inspected. Images and unknown part fields fail closed. Other agents can use the same base URL and client token if they send a supported request shape. Test each client's transcript before rollout.

This route cannot prevent local file reads, shell commands, tool network access, local logs or direct calls to a different model endpoint. Enforce tool permissions in the runtime and restrict alternate egress. The sample credential separates clients from the upstream key. It does not isolate processes running as the same OS user.

## Compare normalized text

Add `"dlp_normalize": true` to a policy file. With inline LiteLLM rules, also enable `dlp_agent_mode`. For example, the following comparison policy matches `지금 송\u200b금해` even with a zero-width space.

```json
{"dlp_patterns":["지금송금해", "DEMO-[0-9]{6}", "DEMO[0-9]{6}"], "dlp_normalize":true}
```

The Rust helper `normalize_for_match` removes U+200B, U+200C, U+200D and U+FEFF, applies NFKC, then removes whitespace including U+001C–001F and ASCII hyphens. Agent policy checks the original field and a comparison copy. Write patterns for the normalized spelling too. Pattern text and code fingerprints are not normalized by this option. No request bytes are rewritten. This pass needs the complete field, can join unrelated words and cannot catch all visually similar characters. Its offsets do not map back to the original.

## Hold Chat text until inspection completes

For a no-tools session, add `--inspect-output` to the gateway command. For a Korean translation task, an operator could also opt into the following rule for two Kana ranges. It can block legitimate multilingual text. Supply a separate `STREAMREDACT_FALLBACK_TOKEN` to the gateway process and approve **both** destinations for all prompt data before enabling this option.

```sh
streamredact-gateway --gateway litellm --base-url http://127.0.0.1:4000 \
  --model demo --policy integration/gateway-policy.json --inspect-output \
  --quality-pattern '(?u:[ぁ-ゖァ-ヺ])' --fallback-base-url http://127.0.0.1:4001 \
  --cooldown-seconds 30 --max-response-bytes 4194304 --response-timeout 120
```

- The default forwards successful responses as received. The guarded profile handles one Chat text choice, JSON or SSE, with `stop` or `length`. SSE accepts LF or CRLF, comments, one data line per event, and a final `[DONE]`. Tool calls, reasoning deltas, missing termination and unsupported shapes fail closed. Responses and Anthropic output checks are unsupported.
- Each SSE delta feeds a Rust scan. Before any successful response starts, the gateway checks the joined text including optional normalization, nested JSON text and code fingerprints. A successful reply gets a new ID and envelope with the pinned model, text, finish reason and optional basic token counters. SSE delivers one combined content event. Provider extensions and the original event timing are discarded.
- The defaults cap each attempt at 4 MiB of wire data, 16,384 records including `[DONE]` and a 120-second asynchronous deadline. Decoding, buffering and re-encoding use additional memory. The caller waits for completion before the first token. Synchronous scans can occupy the event loop. A response denial cannot undo the model request.
- A privacy match returns 403. Invalid or oversized output returns 502 and timeout returns 504. None causes a second attempt. Only a complete, privacy-safe quality miss can trigger one retry. A quality miss without a fallback returns 502. Rewrites and vetoes run once. Both origins receive the same verified body and their own credentials. This can double model cost. Disable additional retries at other layers.
- With fallback enabled, a quality miss cools that origin for 30 seconds by default, per gateway instance. A subsequent request can go directly to the approved alternate during cooldown. If both miss, the call returns 502. Further calls return 503 while neither origin is eligible. This state is in memory and is not shared between processes.

The [live LiteLLM test](test_gateway.py) runs both JSON and SSE through the installed CLI. Its counting mock receives all four allowed-input requests, while the client sees two safe replies and two output denials. See [response tests](test_output_guard.py) for one-byte framing, privacy precedence, cancellation, credentials and cooldown recovery. The [financial assistant](financial-assistant.md) also illustrates application-specific transforms, trace correlation and audit delivery.
