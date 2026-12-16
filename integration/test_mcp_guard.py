"""A kagent worker may call read_file but cannot upload a secret or receive one."""

import asyncio
import json
import unittest

from streamredact_adapter.agent import AgentPolicy
from streamredact_adapter.mcp import McpGuard
from streamredact_native import Scanner

JSON = [(b"content-type", b"application/json")]
CALL = {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
        "params": {"name": "read_file", "arguments": {"path": "README.md"}}}


def result(text):
    return json.dumps({"jsonrpc": "2.0", "id": 7,
                       "result": {"content": [{"type": "text", "text": text}]}}).encode()


class McpGuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.policy = AgentPolicy(Scanner([r"DEMO-[0-9]{6}"], []))
        self.guard = McpGuard(self.tool, self.policy, max_body_bytes=512, max_in_flight=1)
        self.calls = []
        self.output = result("public text")
        self.status = 200
        self.headers = JSON
        self.sent = []

    async def tool(self, scope, receive, send):
        self.calls.append((await receive())["body"])
        await send({"type": "http.response.start", "status": self.status, "headers": self.headers})
        await send({"type": "http.response.body", "body": self.output[:-3], "more_body": True})
        self.assertEqual(self.sent, [])
        await send({"type": "http.response.body", "body": self.output[-3:]})

    async def invoke(self, request=CALL, **kwargs):
        raw = request if isinstance(request, bytes) else json.dumps(request).encode()
        chunks = iter(raw)

        async def receive():
            byte = next(chunks, None)
            if byte is None:
                return {"type": "http.request"}
            return {"type": "http.request", "body": bytes([byte]), "more_body": True}

        async def send(event):
            self.sent.append(event)

        self.sent = []
        scope = {"type": "http", "path": "/mcp", "method": "POST", "headers": JSON}
        await self.guard({**scope, **kwargs}, receive, send)
        start, end = self.sent
        self.assertNotIn(b"DEMO", repr(start).encode())
        self.assertNotIn(b"DEMO", end["body"])
        return start["status"], end["body"]

    async def test_clean_tool_round_trip_and_discovery(self):
        peer = {"name": "demo", "version": "1"}
        handshake = {"protocolVersion": "2025-11-25", "capabilities": {}}
        for method, params, expected in (
            ("server/discover", {}, {"serverInfo": peer}),
            ("initialize", {**handshake, "clientInfo": peer}, {**handshake, "serverInfo": peer}),
            ("ping", {}, {}),
            ("tools/list", {}, {"tools": [{"name": "read_file", "inputSchema": {"type": "object"}}]}),
            ("tools/call", CALL["params"], {"content": [{"type": "text", "text": "public text"}]}),
        ):
            request = {**CALL, "method": method, "params": params}
            self.output = json.dumps({"jsonrpc": "2.0", "id": 7, "result": expected}).encode()
            self.assertEqual(await self.invoke(request), (200, self.output))
            self.assertEqual(self.calls[-1], json.dumps(request).encode())
        self.status, self.output, self.headers = 202, b"", []
        notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        self.assertEqual(await self.invoke(notification), (202, b""))

    async def assert_blocked(self, request=CALL):
        status, body = await self.invoke(request)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"jsonrpc": "2.0", "id": 7, "result": {
            "isError": True, "content": [{"type": "text", "text": "Blocked by DLP policy"}],
        }})

    async def test_forbidden_call_never_enters_tool(self):
        for request in (json.dumps(CALL).replace("README.md", r"DEMO-\u003123456").encode(),
                        {**CALL, "params": {"name": "DEMO-123456"}},
                        {**CALL, "params": {"name": "f", "_meta": {"DEMO-123456": True}}}):
            await self.assert_blocked(request)
        self.assertEqual((await self.invoke({**CALL, "id": "DEMO-123456"}))[0], 403)
        self.assertFalse(self.calls)

    async def test_combined_argument_policy_precedes_dispatch(self):
        policy = AgentPolicy(Scanner([], [("account", "transfer", 12)]))
        self.guard = McpGuard(self.tool, policy)
        params = {"name": "read_file", "arguments": {"account": "transfer"}}
        await self.assert_blocked({**CALL, "params": params})
        self.assertFalse(self.calls)

    async def test_result_is_held_until_last_byte_and_never_echoed(self):
        self.headers = JSON + [(b"x-diagnostic", b"DEMO-123456")]
        for self.output in (result("DEMO-123456"), result(r'{"token":"DEMO-\u003123456"}'),
                            result("ok").replace(b'"content"', b'"structuredContent":{"a":"DEMO-123456"},"content"')):
            await self.assert_blocked()
        self.assertEqual(len(self.calls), 3)
        self.output = result("safe")
        self.assertEqual((await self.invoke())[0], 200)

    async def test_ambiguous_and_unsupported_inputs_do_not_dispatch(self):
        for body in (b"[{}]", b"{", json.dumps(CALL).replace('"id": 7', '"id":1,"id":7').encode(), b'{"method":[]}',
                     {**CALL, "method": "resources/read"}, {**CALL, "id": True},
                     {**CALL, "params": {"name": "read_file", "arguments": []}}):
            self.assertEqual((await self.invoke(body))[0], 400)
        for options in ({"method": "GET"}, {"path": "/mcp/"}, {"raw_path": b"/%6dcp"},
                        {"query_string": b"debug=1"}, {"headers": []}, {"headers": JSON * 2},
                        {"headers": JSON + [(b"content-encoding", b"gzip")]}):
            self.assertIn((await self.invoke(**options))[0], (400, 404, 405, 415))
        self.assertEqual((await self.invoke(method="GET"))[0], 405)
        self.assertIn((b"allow", b"POST"), self.sent[0]["headers"])
        self.assertEqual((await self.invoke(b"x" * 513))[0], 413)
        self.assertFalse(self.calls)

    async def test_uninspectable_reply_fails_closed(self):
        for self.output in (b"bad", result("x" * 512), result("ok").replace(b'"id": 7', b'"id": 8'),
                            result("ok").replace(b'"text"', b'"image"'), b'{"jsonrpc":"2.0","id":7,"error":{}}'):
            self.assertEqual((await self.invoke())[0], 502)
        self.output = result("ok")
        self.headers = [(b"content-type", b"text/event-stream")]
        self.assertEqual((await self.invoke())[0], 502)

    async def test_capacity_held_until_result_and_released_after_cancel(self):
        started = asyncio.Event()

        async def slow_tool(scope, receive, send):
            started.set()
            await asyncio.Event().wait()

        self.guard = McpGuard(slow_tool, self.policy, max_in_flight=1)
        call = asyncio.create_task(self.invoke())
        await started.wait()
        self.assertEqual((await self.invoke())[0], 429)
        call.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await call
        self.assertEqual((await self.invoke(b"bad"))[0], 400)


if __name__ == "__main__":
    unittest.main()
