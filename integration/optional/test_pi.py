"""Exercise the installed Pi CLI with isolated state, fake keys and scripted loopback models."""

import json
import os
import shutil
import subprocess
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from bifrost_runtime import CHAT, HOST, Provider, ProviderRequest, running_gateway
from streamredact_adapter.agent import AgentPolicy
from streamredact_adapter.gateway import create_gateway
from streamredact_native import Scanner


class ScriptedModel(ProviderRequest):
    def do_POST(self):
        if self.path != CHAT or self.headers.get("authorization") != "Bearer " + self.server.token:
            return self.send_error(403)
        data = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.received += len(data)
        body = json.loads(data)
        self.server.bodies.append(body)
        deltas = [{"role": "assistant", "content": ""}]
        finish = "stop"
        if self.server.read_file and body["messages"][-1]["role"] == "user":
            # The only tool the test model can request reads a fixed synthetic fixture.
            deltas.append({"tool_calls": [{"index": 0, "id": "call_test", "type": "function",
                           "function": {"name": "read", "arguments": '{"path":"fixture.txt"}'}}]})
            finish = "tool_calls"
        else:
            deltas.extend({"content": part} for part in self.server.parts)
        events = []
        for delta in [*deltas, {}]:
            choice = {"index": 0, "delta": delta, "finish_reason": None if delta else finish}
            chunk = {"id": "chatcmpl-test", "model": "demo", "created": 1,
                     "object": "chat.completion.chunk", "choices": [choice]}
            events.append("data: " + json.dumps(chunk))
        self.respond(("\n\n".join([*events, "data: [DONE]"]) + "\n\n").encode(), "text/event-stream")


class PiTests(unittest.TestCase):
    def provider(self, token):
        server = Provider()
        server.RequestHandlerClass = ScriptedModel
        server.token = token
        server.read_file = False
        server.parts = ["safe", " answer"]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        self.primary = self.provider("main-test")
        self.secondary = self.provider("backup-test")
        self.policy = AgentPolicy(Scanner(["지금송금해", r"DEMO-[0-9]{6}"], []), normalize=True)
        self.options = dict(gateway="litellm", model="demo", client_token="client-test",
                            base_url=f"http://{HOST}:{self.primary.server_port}", token=self.primary.token)

    def pi(self, port, prompt, *, fixture=None):
        with TemporaryDirectory() as directory:
            agent = Path(directory) / "agent"
            agent.mkdir()
            config = json.loads((Path(__file__).parents[1] / "pi-models.json").read_text())
            config["providers"]["guarded"]["baseUrl"] = f"http://{HOST}:{port}/v1"
            (agent / "models.json").write_text(json.dumps(config))
            (agent / "settings.json").write_text('{"retry":{"enabled":false}}')
            tools = ["--no-tools"]
            if fixture is not None:
                (Path(directory) / "fixture.txt").write_text(fixture)
                tools = ["--tools", "read"]
            env = {"HOME": directory, "PI_CODING_AGENT_DIR": str(agent), "PATH": os.environ["PATH"],
                   "PI_OFFLINE": "1", "STREAMREDACT_CLIENT_TOKEN": "client-test"}
            cmd = [shutil.which("pi") or "pi", "--offline", "--no-extensions", "--no-mcp", "--no-context-files",
                   "--no-skills", "--no-prompt-templates", "--no-session", "--no-approve", "--system-prompt",
                   "Use test data.", *tools, "--provider", "guarded", "--model", "demo", "-p", prompt]
            return subprocess.run(cmd, cwd=directory, env=env, capture_output=True, text=True, timeout=30)

    def test_local_text_and_quality_fallback(self):
        app = create_gateway(self.policy, **self.options, inspect_output=True,
                             quality_patterns=["(?u:[ぁ-ゖァ-ヺ])"], fallback_token=self.secondary.token,
                             fallback_base_url=f"http://{HOST}:{self.secondary.server_port}")
        with running_gateway(app) as (port, _):
            result = self.pi(port, "hello")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "safe answer")
            self.assertEqual(self.primary.bodies[0]["messages"][-1]["content"], [{"type": "text", "text": "hello"}])
            before = self.primary.snapshot()
            self.assertNotEqual(self.pi(port, "지금 송\u200b금해").returncode, 0)
            self.assertEqual(self.primary.snapshot(), before)
            self.primary.parts = ["hidden-prefix テ", "DEMO-12", "3456"]
            blocked = self.pi(port, "output test")
            self.assertNotEqual(blocked.returncode, 0)
            self.assertNotIn("hidden-prefix", blocked.stdout + blocked.stderr)
            self.assertNotIn("DEMO-", blocked.stdout + blocked.stderr)
            self.assertEqual(len(self.primary.bodies), 2)
            self.assertEqual(self.secondary.snapshot(), (0, 0, 0))
            self.primary.parts = ["hidden-prefix テ", "スト"]
            self.secondary.parts = ["approved", " text"]
            retried = self.pi(port, "quality test")
            self.assertEqual(retried.returncode, 0, retried.stderr)
            self.assertEqual(retried.stdout.strip(), "approved text")
            self.assertEqual(len(self.primary.bodies), 3)
            self.assertEqual(self.secondary.bodies, self.primary.bodies[-1:])

    def test_local_read_result_before_next_model_turn(self):
        self.primary.read_file = True
        app = create_gateway(self.policy, **self.options)
        with running_gateway(app) as (port, _):
            result = self.pi(port, "read fixture", fixture="public fixture")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(self.primary.bodies), 2)
            last = self.primary.bodies[-1]["messages"][-1]
            self.assertEqual(last["role"], "tool")
            self.assertIn("public fixture", last["content"])
            denied = self.pi(port, "read fixture", fixture="DEMO-123456")
            self.assertNotEqual(denied.returncode, 0)
            self.assertEqual(len(self.primary.bodies), 3)
            self.assertEqual(self.primary.bodies[-1]["messages"][-1]["role"], "user")
            self.assertNotIn("DEMO-123456", repr(self.primary.bodies))


if __name__ == "__main__":
    unittest.main()
