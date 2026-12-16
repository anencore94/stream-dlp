"""Exercise an installed StreamRedact build against a real Bifrost HTTP process.

A file-reading agent sends Chat, Responses and Anthropic tool transcripts.
For each protocol a clean call and its streamed equivalent reach the provider.
A secret in the arguments or the final upload chunk must leave both the
provider connection and body-byte counts unchanged.
"""
import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

HOST = "127.0.0.1"
CHAT = "/v1/chat/completions"
RESPONSES = "/v1/responses"
MESSAGES = "/v1/messages"
ANTHROPIC_MODEL = "claude-sonnet-4-20250514"
PROTOCOLS = {
    "chat": (CHAT, "openai/gpt-4o-mini"),
    "responses": (RESPONSES, "openai/gpt-4o-mini"),
    "anthropic": (MESSAGES, f"anthropic/{ANTHROPIC_MODEL}"),
}
CLIENT_KEY = "local-client"


def transcript(protocol, result="public README", *, escaped=False, stream=False):
    _, model = PROTOCOLS[protocol]
    arguments = r'{"path":"DEMO-\u003123456"}' if escaped else '{"path":"README.md"}'
    if protocol == "responses":
        return json.dumps({
            "model": model, "stream": stream, "store": False,
            "tools": [{"type": "function", "name": "read_file", "parameters": {"type": "object"}}],
            "input": [
                {"role": "user", "content": "Summarize the file."},
                {"type": "function_call", "call_id": "call1", "name": "read_file", "arguments": arguments},
                {"type": "function_call_output", "call_id": "call1", "output": result},
            ],
        }).encode()
    if protocol == "anthropic":
        # Anthropic carries tool input as an object, so escape on the outer JSON wire.
        body = json.dumps({
            "model": model, "stream": stream, "max_tokens": 128,
            "tools": [{"name": "read_file", "input_schema": {"type": "object"}}],
            "messages": [
                {"role": "user", "content": "Summarize the file."},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "call1",
                    "name": "read_file", "input": json.loads(arguments)}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call1", "content": result}]},
            ],
        }).encode()
        return body.replace(b"DEMO-1", br"DEMO-\u0031") if escaped else body
    return json.dumps({
        "model": model, "stream": stream,
        "tools": [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}],
        "messages": [
            {"role": "user", "content": "Summarize the file."},
            {"role": "assistant", "tool_calls": [{"id": "call1", "type": "function",
                "function": {"name": "read_file", "arguments": arguments}}]},
            {"role": "tool", "tool_call_id": "call1", "content": result},
        ],
    }).encode()


class Provider(ThreadingHTTPServer):
    def __init__(self, handler=None):
        super().__init__((HOST, 0), handler or ProviderRequest)
        self.connections = self.received = 0
        self.bodies = []

    def get_request(self):
        result = super().get_request()
        self.connections += 1
        return result

    def snapshot(self):
        return self.connections, self.received, len(self.bodies)


class ProviderRequest(BaseHTTPRequestHandler):
    rbufsize = 0

    def log_message(self, *args):
        pass

    def respond(self, body, mime="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        # Bifrost probes both configured providers on startup.
        if self.headers.get("x-api-key"):
            return self.respond(json.dumps({
                "data": [{"type": "model", "id": ANTHROPIC_MODEL, "display_name": "Mock"}], "has_more": False,
            }).encode())
        self.respond(b'{"object":"list","data":[{"id":"gpt-4o-mini","object":"model","owned_by":"openai"}]}')

    def do_POST(self):
        if self.path == MESSAGES:
            if (self.headers.get("x-api-key") != "sk-ant-test-mock"
                    or self.headers.get("anthropic-version") != "2023-06-01"):
                return self.send_error(403)
        elif self.path not in (CHAT, RESPONSES) or self.headers.get("Authorization") != "Bearer sk-test-mock":
            return self.send_error(403)
        body = self.read_body()
        if body is None:
            return
        if self.path == RESPONSES:
            return self.respond_responses(body.get("stream"))
        if self.path == MESSAGES:
            return self.respond_messages(body.get("stream"))
        common = {"id": "chatcmpl-test", "created": 1, "model": "gpt-4o-mini"}
        message = {"role": "assistant", "content": "ok"}
        if body.get("stream"):
            events = []
            for delta, finish in ((message, None), ({}, "stop")):
                choice = {"index": 0, "delta": delta, "finish_reason": finish}
                events.append("data: " + json.dumps({**common, "object": "chat.completion.chunk", "choices": [choice]}))
            return self.respond(("\n\n".join([*events, "data: [DONE]"]) + "\n\n").encode(), "text/event-stream")
        self.respond(json.dumps({**common, "object": "chat.completion", "choices": [
            {"index": 0, "message": message, "finish_reason": "stop"},
        ]}).encode())

    def read_body(self):
        remaining = int(self.headers["Content-Length"])
        data = bytearray()
        while remaining:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                return
            self.server.received += len(chunk)
            data.extend(chunk)
            remaining -= len(chunk)
        body = json.loads(data)
        self.server.bodies.append((self.path, body))
        return body

    def events(self, *events):
        data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        self.respond(data.encode(), "text/event-stream")

    def respond_responses(self, stream):
        reply = {
            "id": "resp_test", "object": "response", "status": "completed", "created_at": 1, "model": "gpt-4o-mini",
            "output": [{"id": "msg_test", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": "ok", "annotations": []}]}],
            "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3},
        }
        if not stream:
            return self.respond(json.dumps(reply).encode())
        self.events(
            {"type": "response.created", "sequence_number": 0,
             "response": {**reply, "status": "in_progress", "output": [], "usage": None}},
            {"type": "response.output_text.delta", "sequence_number": 1,
             "item_id": "msg_test", "output_index": 0, "content_index": 0, "delta": "ok"},
            {"type": "response.completed", "sequence_number": 2, "response": reply},
        )

    def respond_messages(self, stream):
        reply = {
            "type": "message", "id": "msg_test", "role": "assistant", "model": ANTHROPIC_MODEL,
            "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
            "usage": {"input_tokens": 2, "output_tokens": 1},
        }
        if not stream:
            return self.respond(json.dumps(reply).encode())
        self.events(
            {"type": "message_start", "message": {**reply, "content": [], "stop_reason": None}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
            {"type": "message_stop"},
        )


def configure(directory, provider_port):
    # No remote pricing download, model key, user config, or persistent logs.
    catalog = directory / "catalog.json"
    providers = {"openai": ("gpt-4o-mini", "sk-test-mock"), "anthropic": (ANTHROPIC_MODEL, "sk-ant-test-mock")}
    catalog.write_text(json.dumps({model: {
        "provider": provider, "mode": "chat", "supports_function_calling": True,
        "input_cost_per_token": 0, "output_cost_per_token": 0,
    } for provider, (model, _) in providers.items()}))
    config = {
        "framework": {"pricing": {
            "pricing_url": catalog.as_uri(), "model_parameters_url": catalog.as_uri(),
            "mcp_library_sync_interval": 0, "live_models_sync_interval": 0,
        }},
        "client": {"enforce_auth_on_inference": True, "enable_logging": False, "disable_content_logging": True},
        "logs_store": {"enabled": False},
        "providers": {provider: {
            "keys": [{"name": f"mock-{provider}", "value": key, "models": [model], "weight": 1}],
            "network_config": {"base_url": f"http://{HOST}:{provider_port}", "allow_private_network": True,
                               "max_retries": 0},
        } for provider, (model, key) in providers.items()},
        "governance": {"virtual_keys": [{
            "id": "vk-test", "name": "streamredact", "value": "env.TEST_VK", "is_active": True,
            "provider_configs": [{"provider": provider, "allowed_models": [model],
                                  "key_ids": ["*"], "weight": 1} for provider, (model, _) in providers.items()],
        }]},
    }
    (directory / "config.json").write_text(json.dumps(config))


def request(port, token, chunks=None, *, path=CHAT, direct=False):
    client = http.client.HTTPConnection(HOST, port, timeout=10)
    try:
        if chunks is None:
            client.request("GET", "/health")
        else:
            auth = {"x-api-key": token} if path == MESSAGES else {"Authorization": f"Bearer {token}"}
            if direct:
                auth = {"x-bf-vk": token}
            if path == MESSAGES:
                auth["anthropic-version"] = "2023-06-01"
                if direct:
                    path = "/anthropic" + path
            client.request("POST", path, body=iter(chunks), encode_chunked=True,
                           headers={"Content-Type": "application/json", **auth})
        response = client.getresponse()
        return response.status, response.getheader("Content-Type", ""), response.read()
    finally:
        client.close()


@contextmanager
def bifrost(binary, provider_port):
    with TemporaryDirectory(prefix="streamredact-bifrost-") as tmp:
        configure(Path(tmp), provider_port)
        with socket.socket() as sock:
            sock.bind((HOST, 0))
            port = sock.getsockname()[1]
        token = "sk-bf-" + secrets.token_hex(24)
        env = {"HOME": tmp, "TEST_VK": token, "BIFROST_DISABLE_ONBOARDING": "true",
               "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
               "NO_PROXY": "localhost,127.0.0.1"}
        process = subprocess.Popen([binary, "-host", HOST, "-port", str(port), "-app-dir", tmp, "-log-level", "error"],
                                   env=env, cwd=tmp, stdout=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 45
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    if request(port, None)[0] == 200:
                        break
                except OSError:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError("Bifrost failed to start")
            yield port, token
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def gateway(port, token, protocol, *, native_hook=None):
    from streamredact_adapter.agent import AgentPolicy
    from streamredact_adapter.gateway import create_gateway
    from streamredact_native import Scanner

    policy = AgentPolicy(Scanner([r"\bDEMO-[0-9]{6}\b"], []))
    app = create_gateway(policy, gateway="bifrost", base_url=f"http://{HOST}:{port}",
                         model=PROTOCOLS[protocol][1], token=token, client_token=CLIENT_KEY, protocol=protocol,
                         native_hook=native_hook)
    return running_gateway(app)


@contextmanager
def running_gateway(app):
    waiting = threading.Event()

    async def observed(scope, receive, send):
        received = False

        async def read():
            nonlocal received
            if received:
                waiting.set()
            event = await receive()
            received = bool(event.get("body"))
            return event

        await app(scope, read, send)

    with socket.socket() as sock:
        sock.bind((HOST, 0))
        sock.listen()
        server = uvicorn.Server(uvicorn.Config(observed, lifespan="on", log_level="error", access_log=False))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                if not worker.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("StreamRedact failed to start")
                time.sleep(0.05)
            yield sock.getsockname()[1], waiting
        finally:
            server.should_exit = True
            worker.join(timeout=15)
            if worker.is_alive():
                raise RuntimeError("StreamRedact failed to stop")


class BifrostTests(unittest.TestCase):
    def test_guarded_file_reader(self):
        with Provider() as provider:
            threading.Thread(target=provider.serve_forever, daemon=True).start()
            try:
                with bifrost(BINARY, provider.server_port) as (port, token):
                    self.assertEqual(request(port, "wrong", [transcript("chat")])[0], 401)
                    self.assertEqual(provider.bodies, [])
                    for protocol, (path, _) in PROTOCOLS.items():
                        with self.subTest(protocol=protocol):
                            start = len(provider.bodies)
                            status, _, _ = request(port, "wrong", [transcript(protocol)], path=path, direct=True)
                            self.assertEqual(status, 401)
                            self.assertEqual(len(provider.bodies), start)
                            with gateway(port, token, protocol) as (front, waiting):
                                self.exercise(provider, front, waiting, protocol)
                            if os.getenv("STREAMREDACT_TEST_NATIVE_HOOK") == "1":
                                from private_policy import create_hook

                                with gateway(port, token, protocol, native_hook=create_hook()) as (front, _):
                                    self.exercise_native(provider, front, protocol)
            finally:
                provider.shutdown()

    def exercise_native(self, provider, front, protocol):
        path = PROTOCOLS[protocol][0]
        start = len(provider.bodies)
        status, _, reply = request(front, CLIENT_KEY, [transcript(protocol, "PRIVATE_LABEL")], path=path)
        self.assertEqual(status, 200, reply[:240])
        self.assertEqual(len(provider.bodies), start + 1)
        delivered = json.dumps(provider.bodies[-1][1])
        self.assertIn("[removed]", delivered)
        self.assertNotIn("PRIVATE_LABEL", delivered)
        before = provider.snapshot()
        for marker, expected in (("INJECT_DLP", 400), ("DENY_NATIVE", 403)):
            data = transcript(protocol, marker)
            cut = data.index(marker.encode()) + len(marker) - 1
            status, _, reply = request(front, CLIENT_KEY, [data[:cut], data[cut:]], path=path)
            self.assertEqual(status, expected, reply[:240])
            self.assertEqual(provider.snapshot(), before)
        print(f"Bifrost {protocol} delivered the masked body. Both native denials added 0 provider bytes.")

    def exercise(self, provider, front, waiting, protocol):
        path, model = PROTOCOLS[protocol]
        start = len(provider.bodies)
        self.assertEqual(request(front, "wrong", [transcript(protocol)], path=path)[0], 401)
        self.assertEqual(len(provider.bodies), start)
        for stream in (False, True):
            status, mime, reply = request(front, CLIENT_KEY, [transcript(protocol, stream=stream)], path=path)
            self.assertEqual(status, 200, reply[:240])
            if stream:
                self.assertIn("text/event-stream", mime)
                terminal = {CHAT: b"[DONE]", RESPONSES: b"response.completed", MESSAGES: b"message_stop"}
                self.assertIn(terminal[path], reply)
                if path != CHAT:
                    delta = b"response.output_text.delta" if path == RESPONSES else b"content_block_delta"
                    self.assertIn(delta, reply)
                self.assertIn(b'"ok"', reply)
            elif path == RESPONSES:
                self.assertEqual(json.loads(reply)["output"][0]["content"][0]["text"], "ok")
            elif path == MESSAGES:
                self.assertEqual(json.loads(reply)["content"][0]["text"], "ok")
            else:
                self.assertEqual(json.loads(reply)["choices"][0]["message"]["content"], "ok")
            self.assertEqual(len(provider.bodies), start + 1 + int(stream))
            actual_path, upstream = provider.bodies[-1]
            self.assertEqual(actual_path, path)
            self.assertEqual(upstream["model"], model.split("/", 1)[1])
            if path == RESPONSES:
                self.assertIs(upstream["store"], False)
                arguments = json.loads(upstream["input"][-2]["arguments"])
                result = upstream["input"][-1]["output"]
            elif path == MESSAGES:
                arguments = upstream["messages"][-2]["content"][0]["input"]
                result = upstream["messages"][-1]["content"][0]["content"][0]["text"]
            else:
                arguments = json.loads(upstream["messages"][-2]["tool_calls"][0]["function"]["arguments"])
                result = upstream["messages"][-1]["content"]
            self.assertEqual(arguments, {"path": "README.md"})
            self.assertEqual(result, "public README")
            before = provider.snapshot()

            def last_chunk(stream=stream, before=before):
                data = transcript(protocol, "DEMO-123456", stream=stream)
                cut = data.index(b"123456") + 5
                waiting.clear()
                yield data[:cut]
                self.assertTrue(waiting.wait(timeout=5), "guard did not request the final chunk")
                self.assertEqual(provider.snapshot(), before)
                yield data[cut:]

            for chunks in ([transcript(protocol, escaped=True, stream=stream)], last_chunk()):
                status, _, reply = request(front, CLIENT_KEY, chunks, path=path)
                self.assertEqual(status, 400, reply[:240])
                self.assertIn(b"Request matched DLP policy", reply)
                self.assertNotIn(b"DEMO-", reply)
                self.assertEqual(provider.snapshot(), before)
        print(f"Bifrost v2.9.0 {protocol}: 2 clean requests including SSE reached the provider. "
              "4 denials including final-chunk matches added 0 connections and 0 provider body bytes.")


if __name__ == "__main__":
    BINARY = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main(verbosity=2)
