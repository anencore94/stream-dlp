"""One-shot PreToolUse hook. An empty decision preserves the host's permission checks."""

import json
import shlex
import sys
from pathlib import Path

from .agent import _load_json
from .rules import load_agent_policy

_DENY = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                               "permissionDecisionReason": "Blocked by StreamRedact"}}
_LIMIT = 1024 * 1024


def blocked(policy, raw):
    if len(raw) > _LIMIT:
        return True
    event = _load_json(raw.decode("utf-8"))
    if not isinstance(event, dict) or event.get("hook_event_name") != "PreToolUse":
        return True
    args = event.get("tool_input")
    if not isinstance(args, dict):
        return True
    return policy.inspect_tool_call(event.get("tool_name"), json.dumps(args, ensure_ascii=False, allow_nan=False))


def hook_config(path):
    """Generate an explicit POSIX command without modifying any agent profile."""
    path = Path(path).resolve(strict=True)
    load_agent_policy(path)
    command = shlex.join([sys.executable, "-I", "-m", "streamredact_adapter.tool_hook", str(path)])
    # Some hosts ignore nonzero exits. Substitute an explicit denial on launch failure.
    fallback = shlex.quote(json.dumps(_DENY))
    command = f"if result=$({command}); then printf '%s' \"$result\"; else printf '%s' {fallback}; fi"
    return {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": command, "timeout": 5}]}]}}


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--print-config":
        print(json.dumps(hook_config(sys.argv[2]), indent=2))
        return
    try:
        deny = len(sys.argv) != 2 or blocked(load_agent_policy(sys.argv[1]), sys.stdin.buffer.read(_LIMIT + 1))
    except Exception:
        deny = True
    print(json.dumps(_DENY if deny else {}))


if __name__ == "__main__":
    main()
