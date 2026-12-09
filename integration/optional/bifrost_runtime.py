"""Exercise an installed Stream DLP build against a real Bifrost HTTP process.

A file-reading agent sends a tool transcript. A clean call and its streamed
equivalent reach the provider. A secret in the arguments or the final upload
chunk must leave both the provider connection and body-byte counts unchanged.
"""
import http.client
import json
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
from stream_dlp_adapter.agent import AgentPolicy
from stream_dlp_adapter.gateway import create_gateway
from stream_dlp_native import Scanner

HOST = "127.0.0.1"
MODEL = "openai/gpt-4o-mini"
PATH = "/v1/chat/completions"
CLIENT_KEY = "local-client"


def transcript(result="public README", *, arguments='{"path":"README.md"}', stream=False):
    return json.dumps({
        "model": MODEL, "stream": stream,
        "tools": [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}],
        "messages": [
            {"role": "user", "content": "Summarize the file."},
            {"role": "assistant", "tool_calls": [{"id": "call1", "type": "function",
                "function": {"name": "read_file", "arguments": arguments}}]},
            {"role": "tool", "tool_call_id": "call1", "content": result},
        ],
    }).encode()


class Provider(ThreadingHTTPServer):
    def __init__(self):
        super().__init__((HOST, 0), ProviderRequest)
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
        # Bifrost probes the configured OpenAI endpoint on startup.
        self.respond(b'{"object":"list","data":[{"id":"gpt-4o-mini","object":"model","owned_by":"openai"}]}')

    def do_POST(self):
        if self.path != PATH or self.headers.get("Authorization") != "Bearer sk-test-mock":
            return self.send_error(403)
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
        self.server.bodies.append(body)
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


def configure(directory, provider_port):
    # No remote pricing download, model key, user config, or persistent logs.
    catalog = directory / "catalog.json"
    catalog.write_text(json.dumps({"gpt-4o-mini": {
        "provider": "openai", "mode": "chat", "supports_function_calling": True,
        "input_cost_per_token": 0, "output_cost_per_token": 0,
    }}))
    config = {
        "framework": {"pricing": {
            "pricing_url": catalog.as_uri(), "model_parameters_url": catalog.as_uri(),
            "mcp_library_sync_interval": 0, "live_models_sync_interval": 0,
        }},
        "client": {"enforce_auth_on_inference": True, "enable_logging": False, "disable_content_logging": True},
        "logs_store": {"enabled": False},
        "providers": {"openai": {
            "keys": [{"name": "mock", "value": "sk-test-mock", "models": ["gpt-4o-mini"], "weight": 1}],
            "network_config": {"base_url": f"http://{HOST}:{provider_port}", "allow_private_network": True,
                               "max_retries": 0},
        }},
        "governance": {"virtual_keys": [{
            "id": "vk-test", "name": "stream-dlp", "value": "env.TEST_VK", "is_active": True,
            "provider_configs": [{"provider": "openai", "allowed_models": ["gpt-4o-mini"],
                                  "key_ids": ["*"], "weight": 1}],
        }]},
    }
    (directory / "config.json").write_text(json.dumps(config))


def request(port, token, chunks=None):
    client = http.client.HTTPConnection(HOST, port, timeout=10)
    try:
        if chunks is None:
            client.request("GET", "/health")
        else:
            client.request("POST", PATH, body=iter(chunks), encode_chunked=True, headers={
                "Content-Type": "application/json", "Authorization": f"Bearer {token}",
            })
        response = client.getresponse()
        return response.status, response.getheader("Content-Type", ""), response.read()
    finally:
        client.close()


@contextmanager
def bifrost(binary, provider_port):
    with TemporaryDirectory(prefix="stream-dlp-bifrost-") as tmp:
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


@contextmanager
def gateway(port, token):
    policy = AgentPolicy(Scanner([r"\bDEMO-[0-9]{6}\b"], []))
    app = create_gateway(policy, gateway="bifrost", base_url=f"http://{HOST}:{port}",
                         model=MODEL, token=token, client_token=CLIENT_KEY)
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
                    raise RuntimeError("Stream DLP failed to start")
                time.sleep(0.05)
            yield sock.getsockname()[1], waiting
        finally:
            server.should_exit = True
            worker.join(timeout=15)
            if worker.is_alive():
                raise RuntimeError("Stream DLP failed to stop")


class BifrostTests(unittest.TestCase):
    def test_guarded_file_reader(self):
        with Provider() as provider:
            threading.Thread(target=provider.serve_forever, daemon=True).start()
            try:
                with bifrost(BINARY, provider.server_port) as (port, token):
                    self.assertEqual(request(port, "wrong", [transcript()])[0], 401)
                    with gateway(port, token) as (front, waiting):
                        self.exercise(provider, front, waiting)
            finally:
                provider.shutdown()

    def exercise(self, provider, front, waiting):
        self.assertEqual(request(front, "wrong", [transcript()])[0], 401)
        self.assertEqual(provider.bodies, [])
        for stream in (False, True):
            status, mime, reply = request(front, CLIENT_KEY, [transcript(stream=stream)])
            self.assertEqual(status, 200, reply[:240])
            if stream:
                self.assertIn("text/event-stream", mime)
                self.assertIn(b"[DONE]", reply)
                self.assertIn(b'"ok"', reply)
            else:
                self.assertEqual(json.loads(reply)["choices"][0]["message"]["content"], "ok")
            self.assertEqual(len(provider.bodies), 1 + int(stream))
            upstream = provider.bodies[-1]
            self.assertEqual(upstream["model"], "gpt-4o-mini")
            self.assertEqual(upstream["messages"][-1]["content"], "public README")
            before = provider.snapshot()

            def last_chunk(stream=stream, before=before):
                data = transcript("DEMO-123456", stream=stream)
                cut = data.index(b"123456") + 5
                waiting.clear()
                yield data[:cut]
                self.assertTrue(waiting.wait(timeout=5), "guard did not request the final chunk")
                self.assertEqual(provider.snapshot(), before)
                yield data[cut:]

            for chunks in ([transcript(arguments=r'{"path":"DEMO-\u003123456"}', stream=stream)], last_chunk()):
                status, _, reply = request(front, CLIENT_KEY, chunks)
                self.assertEqual(status, 400, reply[:240])
                self.assertIn(b"Request matched DLP policy", reply)
                self.assertNotIn(b"DEMO-", reply)
                self.assertEqual(provider.snapshot(), before)
        print("Bifrost v2.9.0: 2 clean requests including SSE reached the provider. "
              "4 denials including final-chunk matches added 0 connections and 0 provider body bytes.")


if __name__ == "__main__":
    BINARY = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main(verbosity=2)
