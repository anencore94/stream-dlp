# Stop a local tool call before dispatch

A coding assistant proposes a file read, a shell command or an MCP request. Match the tool name, JSON arguments, nested strings, keys and numbers with a local rule file. A match refuses the action. A clean result leaves the agent's normal permission and sandbox checks in force.

There are two places to check a file read. A pre-tool hook sees the path before the read. The [model gateway](local-agents.md) can also check the **contents** after a permitted read, before they go into the next model request. Use both checks for different risks. The hooks do not parse shell syntax, resolve symlinks, enforce path containment or intercept network connections.

## Install and review

From the checkout root in a dedicated virtual environment, install the development build and try a synthetic tool event. Store executables and rules outside agent-writable directories for deployment.

```sh
python -m pip install --config-settings=maturin.build-args=--locked ./bindings/python
policy="$PWD/integration/gateway-policy.json"
printf '%s\n' '{"hook_event_name":"PreToolUse","tool_name":"Read","tool_input":{"file_path":"DEMO-123456"}}' \
  | streamredact-tool-hook "$policy"
streamredact-tool-hook --print-config "$policy"
```

The first command after installation returns a generic denial. Replacing the path with `public.txt` should return `{}`. The last command prints a POSIX command hook with an absolute Python executable and rule path. It changes no files. Inspect the output before using it. The sample rules match synthetic values only. A deployment might add a pattern for restricted filenames or an MCP destination.

### Pi

```sh
export STREAMREDACT_TOOL_HOOK="$(command -v streamredact-tool-hook)"
export STREAMREDACT_POLICY="$policy"
pi -e "$PWD/integration/pi-tool-guard.ts"
```

The [extension](pi-tool-guard.ts) listens for `tool_call`. It sends a JSON envelope to the checker on standard input. Missing configuration, process errors, a four-second timeout, unexpected output and policy matches all block the call. The synchronous child process adds startup cost and occupies the Pi event loop. Use the [Python API](../bindings/python/README.md) directly in a high-rate Python runtime.

### Claude Code and Codex CLI

Merge the printed `hooks.PreToolUse` entry into the selected profile, preserving existing hooks. The command uses Python isolated mode. A missing interpreter also yields a generic denial. Regenerate the entry when the environment or policy path moves.

| Client | Configuration | Check |
|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/hooks) | User `~/.claude/settings.json` or a dedicated settings file | Review the hook and test both a normally permitted action and a denial. |
| [Codex CLI](https://developers.openai.com/codex/hooks/) | `$CODEX_HOME/hooks.json` or `~/.codex/hooks.json` | Review and trust the exact command in `/hooks`. Review it again after changes. |

The command accepts one UTF-8 JSON event up to 1 MiB. Missing fields, malformed JSON, duplicate keys, invalid policies and oversized events return `permissionDecision: deny`. The checker never prints tool arguments. Its process starts and compiles rules for each call. An untrusted or disabled hook, host timeout or launcher failure can still leave gaps. Codex can continue on hook errors and some hosted tools bypass local events. Other hooks can rewrite inputs. Use the agent sandbox, tool permissions and egress controls independently. Keep host logs and transcripts protected.

## Reproduce the dispatch tests without accounts

On Linux, install [the Codex sandbox prerequisites](https://developers.openai.com/codex/concepts/sandboxing/), including bubblewrap and the distribution-specific AppArmor profile where needed.

The [CLI tests](optional/test_agent_clis.py) use temporary homes and a local HTTP server with fixed replies. A safe `touch` must create a marker. A blocked one must return a denial to the fixture and leave the file absent. Pi also runs a read control and a restricted read. No user profile or model token is needed. Only the isolated Codex test trusts its own generated hook for one invocation. It keeps the workspace-write sandbox. Never reuse that test flag in a user profile.

```sh
python -I integration/test_tool_hook.py -v
(
  set -eu
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  npm install --prefix "$tmp" --no-save --no-fund --no-audit --ignore-scripts \
    @earendil-works/pi-coding-agent@1.4.0 @anthropic-ai/claude-code@2.1.12 @openai/codex@0.170.0
  PATH="$tmp/node_modules/.bin:$PATH" python -I integration/optional/test_agent_clis.py -v
)
```

[Hook contract tests](test_tool_hook.py) cover nested MCP input, missing policy files, an unavailable interpreter and malformed events. The three real CLI tests exercise shell dispatch. MCP coverage here is a protocol fixture.
