"""A stateless MCP server reads synthetic files for a coding agent."""
import http.client
import json
import socket
import threading
import time
import unittest
from contextlib import contextmanager

import uvicorn
from mcp.server.mcpserver import MCPServer
from streamredact_adapter.agent import AgentPolicy
from streamredact_adapter.mcp import McpGuard
from streamredact_native import Scanner


@contextmanager
def live_tools(*, statuses=None):
    calls = []
    server = MCPServer("guarded-reader")

    @server.tool()
    def read_file(path: str) -> str:
        """Read a synthetic file from the test workspace."""
        calls.append(path)
        return "WHEEL-123456" if path == "private.txt" else "public text"

    app = server.streamable_http_app(stateless_http=True, json_response=True)
    guarded = McpGuard(app, AgentPolicy(Scanner([r"\bWHEEL-[0-9]{6}\b"], [])))
    async def observed(scope, receive, send):
        async def record(event):
            if (statuses is not None and event["type"] == "http.response.start"
                    and scope["method"] == "POST"):
                statuses.append(event["status"])
            await send(event)
        await guarded(scope, receive, record)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        http = uvicorn.Server(uvicorn.Config(observed, log_level="error", access_log=False))
        worker = threading.Thread(target=http.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 15
            while not http.started:
                if not worker.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("MCP startup failed")
                time.sleep(0.05)
            yield sock.getsockname()[1], calls
        finally:
            http.should_exit = True
            worker.join(timeout=10)
            if worker.is_alive():
                raise RuntimeError("MCP shutdown failed")


class ToolWireTests(unittest.TestCase):
    def test_dispatch_and_result_boundaries(self):
        with live_tools() as (port, calls):
            def call(path):
                payload = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                      "params": {"name": "read_file", "arguments": {"path": path}}}).encode()
                client = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                try:
                    client.request("POST", "/mcp", iter([payload[:8], payload[8:]]), headers={
                        "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                        "MCP-Protocol-Version": "2025-11-25",
                    }, encode_chunked=True)
                    response = client.getresponse()
                    return response.status, response.read()
                finally:
                    client.close()

            status, reply = call("WHEEL-123456")
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(reply)["result"]["isError"])
            self.assertNotIn(b"WHEEL-", reply)
            self.assertEqual(calls, [])
            status, reply = call("private.txt")
            self.assertEqual(status, 200, reply)
            self.assertTrue(json.loads(reply)["result"]["isError"])
            self.assertNotIn(b"WHEEL-", reply)
            self.assertEqual(calls, ["private.txt"])
            status, reply = call("README.md")
            self.assertEqual(status, 200, reply)
            self.assertIn(b"public text", reply)
            self.assertEqual(calls, ["private.txt", "README.md"])


if __name__ == "__main__":
    unittest.main()
