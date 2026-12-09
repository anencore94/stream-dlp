"""A coding agent sends tool history through the CLI and LiteLLM to local providers."""
import json
import os
import socket
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import uvicorn
import yaml

from optional.bifrost_runtime import PROTOCOLS, Provider, request, transcript
from test_gateway import CLIENT, POLICY, proxy
from verify import MASTER_KEY


class LiteLLMProtocols(unittest.TestCase):
    def test_clean_and_late_denials(self):
        with TemporaryDirectory() as tmp, Provider() as provider, socket.socket() as sock:
            config = Path(tmp) / "config.yaml"
            origin = f"http://127.0.0.1:{provider.server_port}"
            routes = []
            for protocol, base, key in (("responses", origin + "/v1", "sk-test-mock"),
                                        ("anthropic", origin, "sk-ant-test-mock")):
                model = PROTOCOLS[protocol][1]
                routes.append({"model_name": model, "litellm_params": {
                    "model": model, "api_base": base, "api_key": key}})
            # The in-process Chat hook intentionally rejects other protocols.
            # Protect both native routes with the standalone CLI instead.
            config.write_text(yaml.safe_dump({
                "model_list": routes, "litellm_settings": {"telemetry": False, "num_retries": 0},
                "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY",
                                     "disable_model_info_refresh": True}}))
            env = {"CONFIG_FILE_PATH": str(config), "LITELLM_MASTER_KEY": MASTER_KEY,
                   "LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_TELEMETRY": "False"}
            with patch.dict(os.environ, env):
                from litellm.proxy.proxy_server import app

                entries = []

                async def counted(scope, receive, send):
                    if scope["type"] == "http":
                        entries.append(scope["path"])
                    await app(scope, receive, send)

                sock.bind(("127.0.0.1", 0))
                sock.listen()
                server = uvicorn.Server(uvicorn.Config(counted, log_level="error", access_log=False))
                gateway = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
                mock = threading.Thread(target=provider.serve_forever, daemon=True)
                mock.start()
                gateway.start()
                try:
                    deadline = time.monotonic() + 90
                    while not server.started:
                        if not gateway.is_alive() or time.monotonic() > deadline:
                            self.fail("LiteLLM startup failed")
                        time.sleep(0.05)
                    for protocol in ("responses", "anthropic"):
                        path, model = PROTOCOLS[protocol]
                        with self.subTest(protocol=protocol), proxy(sock.getsockname()[1], POLICY,
                                                                    model=model, protocol=protocol) as port:
                            self.exercise(protocol, path, port, provider, entries)
                finally:
                    server.should_exit = True
                    gateway.join(timeout=15)
                    provider.shutdown()
                    mock.join(timeout=5)
                    self.assertFalse(gateway.is_alive())

    def exercise(self, protocol, path, port, provider, entries):
        for stream in (False, True):
            before = provider.snapshot()
            status, mime, reply = request(port, CLIENT, [transcript(protocol, stream=stream)], path=path)
            self.assertEqual(status, 200, reply[:240])
            self.assertIn(b'"ok"', reply)
            if stream:
                self.assertIn("text/event-stream", mime)
                self.assertIn(b"response.completed" if protocol == "responses" else b"message_stop", reply)
            self.assertEqual(entries[-1], path)
            self.assertEqual(len(provider.bodies), before[2] + 1)
            self.assertGreater(provider.received, before[1])
            self.assertEqual(provider.bodies[-1][0], path)
            self.assertIn("public README", json.dumps(provider.bodies[-1][1]))
            clean = len(entries), provider.snapshot()
            late = transcript(protocol, "DEMO-123456", stream=stream)
            cut = late.index(b"123456") + 5
            for chunks in ([late[:cut], late[cut:]], [transcript(protocol, escaped=True, stream=stream)]):
                status, _, reply = request(port, CLIENT, chunks, path=path)
                self.assertEqual(status, 400, reply[:240])
                self.assertIn(b"Request matched DLP policy", reply)
                self.assertEqual((len(entries), provider.snapshot()), clean)


if __name__ == "__main__":
    unittest.main()
