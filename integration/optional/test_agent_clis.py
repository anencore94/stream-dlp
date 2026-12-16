"""Drive real tool dispatchers with fixed local protocol fixtures and no model accounts."""

import json
import os
import shutil
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from streamredact_adapter.tool_hook import hook_config

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "gateway-policy.json"


def responses(first, cmd):
    item = ({"id": "fc_1", "type": "function_call", "call_id": "call_1", "name": "exec_command",
             "arguments": json.dumps({"cmd": cmd, "login": False})} if first else
            {"id": "msg_2", "type": "message", "role": "assistant",
             "content": [{"type": "output_text", "text": "done"}]})
    yield {"type": "response.created", "response": {"id": "resp_test", "status": "in_progress"}}
    yield {"type": "response.output_item.done", "output_index": 0, "item": item}
    yield {"type": "response.completed", "response": {
        "id": "resp_test", "status": "completed", "output": [item],
        "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}}


def messages(first, cmd):
    yield {"type": "message_start", "message": {
        "id": "msg_test", "type": "message", "role": "assistant", "model": "claude-sonnet-4-5-20250929",
        "content": [], "stop_reason": None, "usage": {"input_tokens": 1, "output_tokens": 0}}}
    block = ({"type": "tool_use", "name": "Bash", "id": "toolu_test", "input": {}} if first
             else {"type": "text", "text": ""})
    yield {"type": "content_block_start", "index": 0, "content_block": block}
    delta = ({"type": "input_json_delta", "partial_json": json.dumps({"command": cmd})}
             if first else {"type": "text_delta", "text": "done"})
    yield {"type": "content_block_delta", "index": 0, "delta": delta}
    yield {"type": "content_block_stop", "index": 0}
    yield {"type": "message_delta", "delta": {"stop_reason": "tool_use" if first else "end_turn",
                                              "stop_sequence": None}, "usage": {"output_tokens": 1}}
    yield {"type": "message_stop"}


def chat(first, cmd):
    item = {"role": "assistant", "content": "done"}
    if first:
        read = cmd.startswith("read ")
        args = {"path": cmd[5:]} if read else {"command": cmd}
        item = {"role": "assistant", "tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                "function": {"name": "read" if read else "bash", "arguments": json.dumps(args)}}]}
    for delta in [item, {}]:
        reason = None if delta else ("tool_calls" if first else "stop")
        yield {"id": "c", "model": "demo", "object": "chat.completion.chunk", "created": 1,
               "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        path = self.path.split("?")[0]
        protocol = {"/v1/messages": messages, "/v1/responses": responses, "/v1/chat/completions": chat}.get(path)
        if not protocol:
            return self.send_error(404)
        payload = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.turns.append(payload)
        events = protocol(len(self.server.turns) == 1, self.server.cmd)
        wire = "".join(("" if protocol is chat else f"event: {e['type']}\n")
                       + "data: " + json.dumps(e) + "\n\n" for e in events)
        if protocol is chat:
            wire += "data: [DONE]\n\n"
        data = wire.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def configure(client, work, origin):
    home = work / "home"
    home.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "SHELL": "/bin/bash", "TERM": "dumb"}
    binary = shutil.which(client)
    if not binary:
        raise RuntimeError(f"Install {client} to run this optional check")
    config = json.dumps(hook_config(POLICY))
    if client == "pi":
        profile = json.loads((ROOT / "pi-models.json").read_text())
        profile["providers"]["guarded"]["baseUrl"] = origin + "/v1"
        (home / "models.json").write_text(json.dumps(profile))
        env.update(PI_CODING_AGENT_DIR=str(home), PI_OFFLINE="1", STREAMREDACT_CLIENT_TOKEN="fixture",
                   STREAMREDACT_TOOL_HOOK=str(Path(sys.executable).with_name("streamredact-tool-hook")),
                   STREAMREDACT_POLICY=str(POLICY))
        return [binary, "--offline", "--no-extensions", "-e", str(ROOT / "pi-tool-guard.ts"),
                "--no-context-files", "--no-mcp", "--no-skills", "--no-prompt-templates", "--no-session",
                "--no-approve", "--tools", "bash,read", "--provider", "guarded", "--model", "demo", "-p", "test"], env
    if client == "claude":
        env.update(CLAUDE_CONFIG_DIR=str(home), ANTHROPIC_BASE_URL=origin, ANTHROPIC_API_KEY="fixture",
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1")
        (home / "settings.json").write_text(config)
        return [binary, "--setting-sources", "user", "--strict-mcp-config", "--tools", "Bash",
                "--allowedTools", "Bash(touch public.txt)", "Bash(touch DEMO-123456)", "--permission-mode", "acceptEdits",
                "--system-prompt", "Use test data.", "-p", "test"], env
    env.update(CODEX_HOME=str(home))
    (home / "hooks.json").write_text(config)
    (home / "config.toml").write_text(f'''model_provider = "fixture"
model = "gpt-5.4"
approval_policy = "never"
[model_providers.fixture]
name = "Local fixture"
base_url = "{origin}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
''')
    # Only this test-generated hook is loaded from an empty temporary CODEX_HOME.
    return [binary, "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "workspace-write",
            "--dangerously-bypass-hook-trust", "test"], env


class AgentCliTests(unittest.TestCase):
    def exercise(self, client, *, read=False):
        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for filename, allowed in (("public.txt", True), ("DEMO-123456", False)):
                    with TemporaryDirectory() as directory:
                        server.turns = []
                        server.cmd = ("read " if read else "touch ") + filename
                        work = Path(directory)
                        if read:
                            (work / filename).write_text("synthetic-file-contents")
                        args, env = configure(client, work, f"http://127.0.0.1:{server.server_port}")
                        result = subprocess.run(args, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                                capture_output=True, text=True, timeout=35)
                        self.assertEqual(result.returncode, 0, result.stderr[-800:] + result.stdout[-300:])
                        # Claude can send a separate command-summary request.
                        if client == "claude":
                            followups = [q for q in server.turns if any(
                                isinstance(part, dict) and part.get("type") == "tool_result"
                                for part in q["messages"][-1]["content"])]
                        else:
                            followups = server.turns[1:]
                        self.assertEqual(len(followups), 1, result.stderr[-800:])
                        if read:
                            self.assertEqual("synthetic-file-contents" in json.dumps(followups[0]), allowed)
                        else:
                            self.assertEqual((work / filename).exists(), allowed,
                                             result.stderr[-800:] + str(followups[0].get("input", [])[-1:])[:400])
                        self.assertEqual("Blocked by StreamRedact" in json.dumps(followups[0]), not allowed)
            finally:
                server.shutdown()

    def test_pi(self):
        self.exercise("pi")

    def test_pi_read(self):
        self.exercise("pi", read=True)

    def test_claude(self):
        self.exercise("claude")

    def test_codex(self):
        self.exercise("codex")


if __name__ == "__main__":
    unittest.main()
