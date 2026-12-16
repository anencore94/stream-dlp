"""A kagent Actor has access to the entire origin of its ModelConfig."""
import http.client
import json
import unittest

from streamredact_adapter.agent import AgentPolicy
from streamredact_adapter.kagent import KagentChatGuard
from streamredact_native import Scanner
from test_agent_wire import transcript
from test_chat_ingress import headers, live_gateway, post


class KagentOriginTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_json_and_auth_headers_reach_model_app(self):
        entries, events = [], []

        async def app(scope, receive, send):
            entries.append(scope["headers"])
            self.assertEqual((await receive())["body"], transcript())

        async def receive():
            return {"type": "http.request", "body": transcript()}

        async def send(event):
            events.append(event)

        guard = KagentChatGuard(app, AgentPolicy(Scanner(["private"], [])), model="demo")
        scope = {"type": "http", "path": "/v1/chat/completions", "method": "POST"}
        safe = [(b"content-type", b"application/json"), (b"authorization", b"Bearer synthetic")]
        await guard({**scope, "headers": [*safe, (b"x-litellm-api-base", b"https://invalid.example"),
                                         (b"cookie", b"private")]}, receive, send)
        self.assertEqual(entries, [safe])
        for bad in (safe * 2, safe + [(b"content-encoding", b"gzip")], [], [(b"content-type", b"text/plain")]):
            await guard({**scope, "headers": bad}, receive, send)
            self.assertIn(events[-2]["status"], (400, 415))
        await guard({"type": "websocket"}, receive, send)
        self.assertEqual(events[-1]["type"], "websocket.close")
        self.assertEqual(entries, [safe])


class KagentWireTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        gateway = live_gateway(policy_settings={"dlp_agent_mode": True})
        cls.port, cls.mock, cls.probe = gateway.__enter__()
        cls.addClassCleanup(gateway.__exit__, None, None, None)

    def test_adk_tool_history_and_last_byte(self):
        data = json.loads(transcript())
        data.update(tool_choice="auto", temperature=0.2, max_completion_tokens=512)
        del data["messages"][1]["content"]  # ADK omits content on a tool-only message.
        before = self.mock.snapshot()
        status, reply = post(self.port, [json.dumps(data).encode()], "kagent")
        self.assertEqual(status, 200, reply[:300])
        self.assertEqual(self.mock.snapshot()[0], before[0] + 1)
        self.assertGreater(self.mock.snapshot()[1], before[1])
        self.assertEqual(self.mock.last_body["messages"][-1], data["messages"][-1])
        data["messages"][-1]["content"] = "WHEEL-123456"
        raw = json.dumps(data).encode()
        split = raw.index(b"123456") + 5
        before = self.mock.snapshot()
        entries = self.probe.entered

        def chunks():
            yield raw[:split]
            self.probe.wait_for(lambda: split in self.probe.waiting_after.values())
            self.assertEqual(self.mock.snapshot(), before)
            self.assertEqual(self.probe.entered, entries)
            yield raw[split:]

        status, reply = post(self.port, chunks(), "kagent")
        self.assertEqual(status, 400)
        self.assertIn(b"matched DLP policy", reply)
        self.assertNotIn(b"WHEEL-", reply)
        self.assertEqual(self.probe.entered, entries)
        self.assertEqual(self.mock.snapshot(), before)
        print("\nkagent model guard: final chunk denied, 0 new connections, 0 provider bytes.")

    def test_origin_grant_cannot_select_another_route_or_provider(self):
        before = self.mock.snapshot()
        entries = self.probe.entered
        route = "/v1/chat/completions"
        for path, method, fields in [
            ("/v1/responses", "POST", {}), ("/chat/completions", "POST", {}),
            ("/v1/chat%2fcompletions", "POST", {}), (route + "?model=other", "POST", {}),
            ("/health", "GET", {}), (route, "PUT", {}), (route, "POST", {"model": "other"}),
            (route, "POST", {"api_base": "https://invalid.example"}),
            (route, "POST", {"metadata": {"id": "WHEEL-123456"}}),
            (route, "POST", {"stream_options": {"extra": "WHEEL-123456"}}),
            (route, "POST", {"temperature": "WHEEL-123456"}),
        ]:
            with self.subTest(path=path, method=method, fields=fields):
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
                try:
                    conn.request(method, path, json.dumps({**json.loads(transcript()), **fields}),
                                 headers("kagent"))
                    response = conn.getresponse()
                    self.assertIn(response.status, (400, 404, 405))
                    self.assertNotIn(b"WHEEL-", response.read())
                finally:
                    conn.close()
                self.assertEqual(self.probe.entered, entries)
                self.assertEqual(self.mock.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
