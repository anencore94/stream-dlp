"""Untrusted model tool arguments are screened before a local or MCP tool starts."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from streamredact_adapter.tool_hook import hook_config


class ToolHookTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.policy = Path(temp.name) / "my 'rules'.json"
        self.policy.write_text(json.dumps({"dlp_patterns": [r"DEMO-[0-9]{6}", r"private\.env"]}))
        self.cmd = hook_config(self.policy)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]

    def check(self, event, *, deny=True, cmd=None):
        raw = event if isinstance(event, bytes) else json.dumps(event).encode()
        run = subprocess.run(["/bin/sh", "-c", cmd or self.cmd], input=raw, capture_output=True, timeout=6)
        self.assertEqual(run.returncode, 0)
        self.assertNotIn(b"DEMO-", run.stderr + run.stdout)
        verdict = json.loads(run.stdout)
        if deny:
            self.assertEqual(verdict["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertEqual(verdict["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        else:
            self.assertEqual(verdict, {})

    def test_approval_stays_with_host(self):
        for tool, args in (("Read", {"file_path": "/tmp/private.env"}),
                           ("Bash", {"command": "echo DEMO-123456"}),
                           ("mcp__example__send", {"data": [{"id": "DEMO-123456"}]})):
            event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": args}
            self.check(event)
            self.check({**event, "tool_input": {"file_path": "example.env"}}, deny=False)

    def test_malformed_or_missing_policy_and_launch_failure(self):
        event = {"hook_event_name": "PreToolUse", "tool_name": "read", "tool_input": {}}
        for invalid in (b"bad", b'{"tool_name":"a","tool_name":"b"}', b"x" * 1048577,
                        {**event, "tool_input": []}, {**event, "hook_event_name": "PostToolUse"}):
            self.check(invalid)
        self.check(event, cmd=self.cmd.replace(sys.executable, "/no-such-dlp-interpreter"))
        self.policy.unlink()
        self.check(event)


if __name__ == "__main__":
    unittest.main()
