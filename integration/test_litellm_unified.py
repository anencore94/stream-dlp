"""StreamDlpGuardrail in a live LiteLLM proxy: Chat, Anthropic Messages and
Responses requests, provider replies, streamed replies and masking."""

import json
import os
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
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import yaml

MASTER_KEY = "sk-stream-dlp-unified-test"
# Synthetic values assembled at runtime so repository scanners stay quiet.
AWS = "AKIA" + "Q7ZK3M2PLX4WN8RT"
CARD = "4111 1111 1111 1111"


class Provider(ThreadingHTTPServer):
    """OpenAI-compatible mock that records bodies and replies with configurable text."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), ProviderHandler)
        self.lock = threading.Lock()
        self.bodies = []
        self.reply = "ok"

    def posts(self):
        with self.lock:
            return len(self.bodies)


class ProviderHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with self.server.lock:
            self.server.bodies.append((self.path, body))
            text = self.server.reply
        if self.path.endswith("/responses"):
            payload = {
                "id": "resp_1", "object": "response", "created_at": 1, "status": "completed", "model": "demo",
                "output": [{"type": "message", "id": "msg_1", "status": "completed", "role": "assistant",
                            "content": [{"type": "output_text", "text": text, "annotations": []}]}],
                "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            }
            return self.reply_json(payload)
        if body.get("stream"):
            chunks = [
                {"choices": [{"index": 0, "delta": {"role": "assistant", "content": part}, "finish_reason": None}]}
                for part in (text[: len(text) // 2], text[len(text) // 2:])
            ] + [{"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]
            raw = b"".join(
                b"data: " + json.dumps({"id": "c1", "object": "chat.completion.chunk", "created": 1,
                                        "model": "demo", **c}).encode() + b"\n\n" for c in chunks
            ) + b"data: [DONE]\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        self.reply_json({
            "id": "c1", "object": "chat.completion", "created": 1, "model": "demo",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })

    def reply_json(self, payload):
        raw = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@contextmanager
def proxy(guardrail_params):
    with TemporaryDirectory(prefix="stream-dlp-unified-") as tmp, Provider() as provider:
        thread = threading.Thread(target=provider.serve_forever, daemon=True)
        thread.start()
        config = {
            "model_list": [{"model_name": "demo", "litellm_params": {
                "model": "openai/demo", "api_key": "loopback-test",
                "api_base": f"http://127.0.0.1:{provider.server_port}/v1"}}],
            "guardrails": [{"guardrail_name": "stream-dlp", "litellm_params": {
                "guardrail": "stream_dlp_adapter.litellm.StreamDlpGuardrail",
                "mode": ["pre_call", "post_call"], "default_on": True, **guardrail_params}}],
            "litellm_settings": {"telemetry": False},
            "general_settings": {"master_key": MASTER_KEY, "disable_model_info_refresh": True},
        }
        path = Path(tmp) / "config.yaml"
        path.write_text(yaml.safe_dump(config))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", tmp),
               "LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_TELEMETRY": "False"}
        log = (Path(tmp) / "proxy.log").open("w+")
        process = subprocess.Popen(
            [sys.executable, "-m", "litellm.proxy.proxy_cli", "--config", str(path),
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=tmp, env=env, stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 90
            while True:
                if process.poll() is not None or time.monotonic() > deadline:
                    log.seek(0)
                    raise RuntimeError("LiteLLM did not start:\n" + log.read()[-4000:])
                try:
                    with urlopen(f"http://127.0.0.1:{port}/health/liveliness", timeout=2):
                        break
                except OSError:
                    time.sleep(0.25)
            yield port, provider
        finally:
            process.terminate()
            process.wait(timeout=15)
            log.close()
            provider.shutdown()


def call(port, path, body):
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {MASTER_KEY}",
               "x-api-key": MASTER_KEY, "anthropic-version": "2023-06-01"}
    request = Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode(), headers=headers)
    try:
        response = urlopen(request, timeout=30)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, response.read()


ROUTES = {
    "chat": ("/v1/chat/completions", lambda text: {"model": "demo", "messages": [{"role": "user", "content": text}]}),
    "messages": ("/v1/messages", lambda text: {
        "model": "demo", "max_tokens": 16, "messages": [{"role": "user", "content": text}]}),
    "responses": ("/v1/responses", lambda text: {"model": "demo", "input": text}),
}


class BlockMode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        context = proxy({"dlp_presets": ["secrets", "pii-kr"], "dlp_patterns": [r"\bPROJECT-ORION\b"]})
        cls.port, cls.provider = context.__enter__()
        cls.addClassCleanup(context.__exit__, None, None, None)

    def setUp(self):
        self.provider.reply = "ok"

    def test_requests_on_every_route_are_blocked_before_the_provider(self):
        for route, (path, body) in ROUTES.items():
            for text, rule in ((f"deploy with {AWS}", "secrets/aws-access-key-id"),
                               ("ship project-orion today", "pattern/0")):
                with self.subTest(route=route, rule=rule):
                    before = self.provider.posts()
                    status, reply = call(self.port, path, body(text))
                    self.assertEqual(status, 400, reply[:600])
                    self.assertIn(rule.encode(), reply)
                    self.assertNotIn(AWS.encode(), reply)
                    self.assertEqual(self.provider.posts(), before)

    def test_clean_requests_reach_the_provider_on_every_route(self):
        for route, (path, body) in ROUTES.items():
            with self.subTest(route=route):
                before = self.provider.posts()
                status, reply = call(self.port, path, body("summarize the release notes"))
                self.assertEqual(status, 200, reply[:600])
                self.assertEqual(self.provider.posts(), before + 1)

    def test_provider_replies_with_protected_data_do_not_reach_the_client(self):
        self.provider.reply = f"the customer card is {CARD}"
        for route, (path, body) in ROUTES.items():
            with self.subTest(route=route):
                status, reply = call(self.port, path, body("hello"))
                self.assertNotEqual(status, 200, reply[:600])
                self.assertIn(b"pii-kr/payment-card", reply)
                self.assertNotIn(CARD.encode(), reply)

    def test_streamed_replies_are_withheld_until_the_verdict(self):
        path, body = ROUTES["chat"]
        self.provider.reply = f"use key {AWS} for the upload"
        status, reply = call(self.port, path, body("hello") | {"stream": True})
        # The provider splits the key across two chunks. Neither half may be released.
        self.assertIn(b"secrets/aws-access-key-id", reply)
        for part in (AWS[: len(AWS) // 2], AWS[len(AWS) // 2:], "use key"):
            self.assertNotIn(part.encode(), reply)
        self.provider.reply = "plain words only"
        status, reply = call(self.port, path, body("hello") | {"stream": True})
        self.assertEqual(status, 200)
        text = "".join(
            choice["delta"].get("content") or ""
            for line in reply.split(b"\n\n") if line.startswith(b"data: {")
            for choice in json.loads(line[6:]).get("choices", [])
        )
        self.assertEqual(text, "plain words only")


class MaskMode(unittest.TestCase):
    def test_requests_are_masked_and_replies_are_still_blocked(self):
        with proxy({"dlp_presets": ["secrets"], "dlp_action": "mask"}) as (port, provider):
            path, body = ROUTES["chat"]
            status, reply = call(port, path, body(f"rotate {AWS} tonight"))
            self.assertEqual(status, 200, reply[:600])
            sent = json.dumps(provider.bodies[-1][1])
            self.assertNotIn(AWS, sent)
            self.assertIn("[REDACTED:secrets/aws-access-key-id]", sent)
            self.assertIn("rotate", sent)
            provider.reply = f"your key is {AWS}"
            for stream in (False, True):
                with self.subTest(stream=stream):
                    status, reply = call(port, path, body("hello") | {"stream": stream})
                    self.assertIn(b"secrets/aws-access-key-id", reply)
                    self.assertNotIn(AWS[:10].encode(), reply)
                    self.assertNotIn(AWS[10:].encode(), reply)


if __name__ == "__main__":
    unittest.main()
