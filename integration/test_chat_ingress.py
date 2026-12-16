"""Compare streamed HTTP requests with the real LiteLLM pre_call and count provider bytes."""
import http.client
import json
import os
import shutil
import socket
import threading
import time
import unittest
from contextlib import ExitStack, closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import uvicorn
import yaml
from verify import MASTER_KEY
from verify_wheel import make_config


class WireMock(ThreadingHTTPServer):
    capture_limit = 8192

    """Count accepted connections and payload reads, including partial requests."""
    request_queue_size = 64

    def __init__(self):
        self.changed = threading.Condition()
        self.accepted = self.body_bytes = 0
        self.last_body = None
        super().__init__(("127.0.0.1", 0), ProviderRequest)

    def get_request(self):
        result = super().get_request()
        with self.changed:
            self.accepted += 1
            self.changed.notify_all()
        return result

    def snapshot(self):
        with self.changed:
            return self.accepted, self.body_bytes


class ProviderRequest(BaseHTTPRequestHandler):
    # Unbuffered reads expose bytes received even if a sender stops mid-body.
    rbufsize = 0

    def log_message(self, *args):
        pass

    def do_POST(self):
        remaining = int(self.headers["Content-Length"])
        captured = bytearray() if remaining <= self.server.capture_limit else None
        while remaining:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                return
            with self.server.changed:
                self.server.body_bytes += len(chunk)
                self.server.changed.notify_all()
            if captured is not None:
                captured.extend(chunk)
            remaining -= len(chunk)
        self.server.last_body = json.loads(captured) if captured is not None else None
        response = b'{"id":"cmpl-x","object":"chat.completion","created":1,"model":"demo","choices":[{"index":0,"message":{"role":"assistant","content":"ok"},"finish_reason":"stop"}]}'
        streaming = (self.server.last_body or {}).get("stream")
        if streaming:
            response = (
                b'data: {"id":"cmpl-x","object":"chat.completion.chunk","created":1,"model":"demo",'
                b'"choices":[{"index":0,"delta":{"role":"assistant","content":"ok"},"finish_reason":null}]}\n\n'
                b'data: {"id":"cmpl-x","object":"chat.completion.chunk","created":1,"model":"demo",'
                b'"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
            )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if streaming else "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


class GatewayProbe:
    """Synchronize the sender with the gateway's next receive and downstream entry."""
    def __init__(self):
        self.changed = threading.Condition()
        self.waiting_after = {}
        self.entered = self.completed = 0

    def wait_for(self, predicate):
        with self.changed:
            if not self.changed.wait_for(predicate, timeout=10):
                raise AssertionError("gateway did not reach the expected receive/exit")


@contextmanager
def live_gateway(*, spool_thresholds=None, track_uploads=True, admission_limits=None, policy_settings=None,
                 default_mode="kagent"):
    with TemporaryDirectory(prefix="streamredact-wire-") as tmp, WireMock() as mock, socket.socket() as sock:
        config = Path(tmp) / "config.yaml"
        make_config(config, mock.server_port)
        fixture = Path(__file__).parent / "fixtures" / "chat_rewrite.py"
        shutil.copy(fixture, Path(tmp) / fixture.name)
        settings = yaml.safe_load(config.read_text())
        if policy_settings:
            params = settings["guardrails"][0]["litellm_params"]
            if "dlp_policy_file" in policy_settings:
                params.pop("dlp_patterns")
                params.pop("dlp_proximity")
            params.update(policy_settings)
        # LiteLLM schedules a provider GET /v1/models at startup. Keep the wire
        # mock dedicated to the requests whose connections and bytes we measure.
        settings["general_settings"]["disable_model_info_refresh"] = True
        settings["guardrails"].insert(0, {"guardrail_name": "test-rewrite", "litellm_params": {
            "guardrail": "chat_rewrite.RewriteGuardrail", "mode": "pre_call", "default_on": True}})
        config.write_text(yaml.safe_dump(settings))
        env = {"CONFIG_FILE_PATH": str(config), "LITELLM_MASTER_KEY": MASTER_KEY,
               "LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_TELEMETRY": "False"}
        with patch.dict(os.environ, env):
            from fixtures.chat_rewrite import rewrite
            from litellm.proxy.proxy_server import app as litellm_app
            from streamredact_adapter.ingress import ChatDlpIngress
            from streamredact_adapter.litellm import load_litellm_scanner

            probe = GatewayProbe()

            async def downstream(scope, receive, send):
                if scope["type"] == "http":
                    with probe.changed:
                        probe.entered += 1
                        probe.changed.notify_all()
                await litellm_app(scope, receive, send)

            scanner = load_litellm_scanner(config)
            target = downstream if track_uploads else litellm_app
            paths = {"baseline": target, "stream": ChatDlpIngress(target, scanner),
                     "rewrite": ChatDlpIngress(target, scanner, rewrite=rewrite)}
            if policy_settings and policy_settings.get("dlp_agent_mode"):
                from streamredact_adapter.kagent import KagentChatGuard
                paths["kagent"] = KagentChatGuard(target, scanner, model="demo")
            if admission_limits is not None:
                paths["limited"] = ChatDlpIngress(target, scanner, **admission_limits)
            for name, threshold in (spool_thresholds or {}).items():
                if name in paths:
                    raise ValueError(f"reserved test mode {name}")
                paths[name] = ChatDlpIngress(target, scanner, spool_memory_bytes=threshold)

            async def app(scope, receive, send):
                if scope["type"] != "http":
                    return await litellm_app(scope, receive, send)
                mode = dict(scope["headers"]).get(b"x-test-mode", default_mode.encode()).decode()
                if not track_uploads:
                    return await paths[mode](scope, receive, send)
                client = scope["client"]
                received = 0

                async def counted_receive():
                    nonlocal received
                    with probe.changed:
                        probe.waiting_after[client] = received
                        probe.changed.notify_all()
                    event = await receive()
                    received += len(event.get("body", b""))
                    return event

                try:
                    await paths[mode](scope, counted_receive, send)
                finally:
                    with probe.changed:
                        probe.waiting_after.pop(client, None)
                        probe.completed += 1
                        probe.changed.notify_all()

            sock.bind(("127.0.0.1", 0))
            sock.listen()
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
            upstream = threading.Thread(target=mock.serve_forever, daemon=True)
            gateway = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            upstream.start()
            gateway.start()
            try:
                deadline = time.monotonic() + 90
                while not server.started:
                    if not gateway.is_alive() or time.monotonic() > deadline:
                        raise RuntimeError("LiteLLM startup failed")
                    time.sleep(0.05)
                yield sock.getsockname()[1], mock, probe
            finally:
                server.should_exit = True
                gateway.join(timeout=15)
                mock.shutdown()
                upstream.join(timeout=5)
                if gateway.is_alive():
                    raise RuntimeError("gateway did not stop")


def headers(mode):
    return {"Authorization": f"Bearer {MASTER_KEY}", "Content-Type": "application/json",
            "X-Test-Mode": mode}


def post(port, chunks, mode):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        conn.request("POST", "/v1/chat/completions", body=iter(chunks),
                     headers=headers(mode), encode_chunked=True)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def body(text, *, ascii_only=False):
    return json.dumps({"model": "demo", "messages": [{"role": "user", "content": text}]},
                      ensure_ascii=ascii_only).encode()


MAX_BODY_BYTES = 256
SPOOL_THRESHOLDS = {"64k": 64 * 1024, "256k": 256 * 1024, "1m": 1024 * 1024}


class LiveChatIngressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        cls.port, cls.mock, cls.probe = stack.enter_context(
            live_gateway(spool_thresholds=SPOOL_THRESHOLDS, admission_limits={
                "spool_memory_bytes": 64, "max_body_bytes": MAX_BODY_BYTES, "max_in_flight": 1})
        )

    def assert_case(self, chunks, mode, status, reason=b""):
        accepted, count = self.mock.snapshot()
        actual, reply = post(self.port, chunks, mode)
        self.assertEqual(actual, status, reply[:1000])
        self.assertIn(reason, reply)
        new_accepted, new_count = self.mock.snapshot()
        if status == 200:
            self.assertEqual(new_accepted - accepted, 1)
            self.assertGreater(new_count - count, 0)
        else:
            self.assertEqual((new_accepted, new_count), (accepted, count))

    def test_pre_call_parity_over_http(self):
        matched = b"Request matched DLP policy"
        unsupported = b"Unsupported DLP input"
        clean = json.loads(body("origin"))
        clean["messages"].append({"role": "user", "content": "target"})
        for name, raw, status, reason in [
            ("literal UTF-8", body("계좌🌱"), 200, b""),
            ("escaped UTF-8 and surrogate pair", body("계좌🌱", ascii_only=True), 200, b""),
            ("regex", body("계좌 wheel-123456!"), 400, matched),
            ("escaped field/key and regex", body("WHEEL-123456!").replace(b"content", br"co\u006etent").replace(b"WHEEL-", br"W\u0048EEL\u002d"), 400, matched),
            ("escaped near miss", body("wheel-123456x").replace(b"x", br"\u0078"), 200, b""),
            ("escaped newline in proximity", body("origin\ntarget"), 400, matched),
            ("separate messages", json.dumps(clean).encode(), 200, b""),
            ("multipart", body([{"type":"text","text":"ok"}]), 400, unsupported),
        ]:
            for mode in ("baseline", "stream"):
                for width in (1, 13, len(raw)):
                    with self.subTest(name=name, mode=mode, width=width):
                        self.assert_case((raw[i:i + width] for i in range(0, len(raw), width)),
                                         mode, status, reason)

    def test_body_cap_on_declared_and_streamed_uploads(self):
        payload = body("." * (MAX_BODY_BYTES - len(body(""))))
        self.assertEqual(len(payload), MAX_BODY_BYTES)
        entries, before = self.probe.entered, self.mock.snapshot()

        # Withhold the payload so a response proves the header check precedes reads.
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)) as conn:
            conn.putrequest("POST", "/v1/chat/completions")
            for key, value in headers("limited").items():
                conn.putheader(key, value)
            conn.putheader("Content-Length", str(MAX_BODY_BYTES + 1))
            conn.endheaders()
            with conn.getresponse() as response:
                self.assertEqual(response.status, 413, response.read()[:1000])
        self.assertEqual(self.mock.snapshot(), before)

        def chunks():
            yield payload
            self.probe.wait_for(lambda: len(payload) in self.probe.waiting_after.values())
            self.assertEqual(self.probe.entered, entries)
            self.assertEqual(self.mock.snapshot(), before)
            yield b" "  # Valid trailing JSON whitespace takes the wire body over the cap.

        self.assert_case(chunks(), "limited", 413)
        self.assertEqual(self.probe.entered, entries)
        self.assert_case([payload], "limited", 200)
        self.assertEqual(self.mock.last_body["messages"][0]["content"], json.loads(payload)["messages"][0]["content"])

    def test_upload_admission_recovers_after_allow_and_disconnect(self):
        payload = body("a held request")
        for finish in (True, False):
            with self.subTest(finish=finish):
                entries, before = self.probe.entered, self.mock.snapshot()
                with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)) as conn:
                    conn.putrequest("POST", "/v1/chat/completions")
                    for key, value in headers("limited").items():
                        conn.putheader(key, value)
                    conn.putheader("Transfer-Encoding", "chunked")
                    conn.endheaders()
                    client = conn.sock.getsockname()
                    prefix = payload[:-1]
                    conn.send(f"{len(prefix):x}\r\n".encode() + prefix + b"\r\n")
                    self.probe.wait_for(lambda client=client, prefix=prefix: self.probe.waiting_after.get(client) == len(prefix))

                    self.assert_case([body("another upload")], "limited", 429)
                    self.assertEqual(self.probe.entered, entries)
                    self.assertEqual(self.mock.snapshot(), before)
                    if finish:
                        conn.send(b"1\r\n" + payload[-1:] + b"\r\n0\r\n\r\n")
                        with conn.getresponse() as response:
                            self.assertEqual(response.status, 200, response.read()[:1000])

                self.probe.wait_for(lambda client=client: client not in self.probe.waiting_after)
                calls, count = self.mock.snapshot()
                self.assertEqual(calls - before[0], int(finish))
                self.assertEqual(count > before[1], finish)
                self.assert_case([body("slot recovered")], "limited", 200)

    def test_provider_observes_partial_body(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.mock.server_port, timeout=10)
        before_connections, before_bytes = self.mock.snapshot()
        try:
            conn.putrequest("POST", "/v1/chat/completions")
            conn.putheader("Content-Length", "2")
            conn.endheaders(b"{")
            with self.mock.changed:
                self.assertTrue(self.mock.changed.wait_for(
                    lambda: self.mock.body_bytes > before_bytes, timeout=5))
            self.assertEqual(self.mock.snapshot(), (before_connections + 1, before_bytes + 1))
            conn.send(b"}")
            self.assertEqual(conn.getresponse().status, 200)
        finally:
            conn.close()

    def test_last_chunk_never_enters_litellm_or_provider(self):
        payload = body("ordinary " * 10000 + "WHEEL-123456")
        prefix, suffix = payload.split(b"123456")
        before = self.mock.snapshot()
        entries = self.probe.entered

        def chunks():
            yield prefix
            self.probe.wait_for(lambda: len(prefix) in self.probe.waiting_after.values())
            self.assertEqual(self.probe.entered, entries)
            self.assertEqual(self.mock.snapshot(), before)
            yield b"123456" + suffix

        self.assert_case(chunks(), "stream", 400, b"Request matched DLP policy")
        self.assertEqual(self.probe.entered, entries)
        self.assert_case([prefix, b"123456" + suffix], "baseline", 400, b"Request matched DLP policy")
        allow_before = self.mock.snapshot()
        self.assert_case([prefix, b"12345x" + suffix], "stream", 200)
        allow_after = self.mock.snapshot()
        print(f"\nHeld prefix {len(prefix)} bytes. Late hit: HTTP 400, 0 LiteLLM entries, "
              f"0 provider connections, 0 provider body bytes. Clean control: HTTP 200, "
              f"{allow_after[1] - allow_before[1]} provider body bytes.", flush=True)

    def test_concurrent_last_chunk_deny_at_each_spool_threshold(self):
        size, width = 1024 * 1024, 16 * 1024
        start = b'{"model":"demo","messages":[{"role":"user","content":"'
        end = b'"}]}'
        marker = b" WHEEL-"
        prefix = start + b" " * (size - width - len(start) - len(marker)) + marker
        tail_padding = b" " * (width - 6 - len(end)) + end
        allow_tail = b"12345x" + tail_padding
        deny_tail = b"123456" + tail_padding
        self.assertEqual(len(prefix) + len(deny_tail), size)

        def send_chunk(conn, chunk):
            conn.send(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")

        for mode, threshold in SPOOL_THRESHOLDS.items():
            for clients in (1, 4, 8):
                with self.subTest(threshold=threshold, clients=clients), ExitStack() as stack:
                    before = self.mock.snapshot()
                    entries = self.probe.entered
                    uploads = []
                    for _ in range(clients):
                        conn = stack.enter_context(closing(http.client.HTTPConnection(
                            "127.0.0.1", self.port, timeout=20)))
                        conn.putrequest("POST", "/v1/chat/completions")
                        for key, value in headers(mode).items():
                            conn.putheader(key, value)
                        conn.putheader("Transfer-Encoding", "chunked")
                        conn.endheaders()
                        for offset in range(0, len(prefix), width):
                            send_chunk(conn, prefix[offset:offset + width])
                        uploads.append(conn)

                    # Each ingress has consumed its prefix and is awaiting more bytes.
                    self.probe.wait_for(lambda clients=clients: sum(
                        n == len(prefix) for n in self.probe.waiting_after.values()) == clients)
                    self.assertEqual(self.probe.entered, entries)
                    self.assertEqual(self.mock.snapshot(), before)

                    # Finish the allowed subset while the denied upload stays paused.
                    for conn in uploads[:-1]:
                        send_chunk(conn, allow_tail)
                        conn.send(b"0\r\n\r\n")
                    for conn in uploads[:-1]:
                        with conn.getresponse() as resp:
                            self.assertEqual(resp.status, 200, resp.read()[:1000])
                    after_allow = self.mock.snapshot()
                    allowed = clients - 1
                    self.assertEqual(after_allow[0] - before[0], allowed)
                    self.assertEqual(self.probe.entered, entries + allowed)
                    if allowed:
                        self.assertGreater(after_allow[1] - before[1], 0)

                    # Complete the identifier in the final chunk. Any additional
                    # provider byte or connection now belongs to this denied upload.
                    send_chunk(uploads[-1], deny_tail)
                    uploads[-1].send(b"0\r\n\r\n")
                    with uploads[-1].getresponse() as resp:
                        self.assertEqual(resp.status, 400)
                        self.assertIn(b"Request matched DLP policy", resp.read())
                    self.assertEqual(self.probe.entered, entries + allowed)
                    self.assertEqual(self.mock.snapshot(), after_allow)
                    print(f"\nSpool {threshold} bytes, {clients} held uploads, "
                          f"{allowed} allowed with {after_allow[1] - before[1]} provider bytes. "
                          "Final denial added zero connections and zero body bytes.", flush=True)

    def test_disconnect_before_final_chunk(self):
        prefix = body("unfinished " * 9000)[:-3]
        before = self.mock.snapshot()
        entries, completed = self.probe.entered, self.probe.completed
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.putrequest("POST", "/v1/chat/completions")
            for k, v in headers("stream").items():
                conn.putheader(k, v)
            conn.putheader("Transfer-Encoding", "chunked")
            conn.endheaders()
            conn.send(f"{len(prefix):x}\r\n".encode() + prefix + b"\r\n")
            self.probe.wait_for(lambda: len(prefix) in self.probe.waiting_after.values())
        finally:
            conn.close()
        self.probe.wait_for(lambda: self.probe.completed > completed)
        self.assertEqual(self.probe.entered, entries)
        self.assertEqual(self.mock.snapshot(), before)

    def test_rewrite_uses_final_text(self):
        for mode in ("baseline", "rewrite"):
            with self.subTest(mode=mode):
                self.assert_case([body("add test identifier")], mode, 400, b"Request matched DLP policy")
                self.assert_case([body("redact WHEEL-123456")], mode, 200)
                self.assertEqual(self.mock.last_body["messages"][0]["content"], "redacted")
        # A separate downstream rewrite still passes through the final pre_call.
        self.assert_case([body("add test identifier")], "stream", 400, b"Request matched DLP policy")


if __name__ == "__main__":
    unittest.main()
