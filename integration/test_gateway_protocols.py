"""A private hook can redact a request or veto it before the first upstream byte."""
import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from stream_dlp_adapter.gateway import create_gateway
from stream_dlp_adapter.rules import load_agent_policy

POLICY = load_agent_policy(Path(__file__).with_name("gateway-policy.json"))
PATHS = {"chat": "/v1/chat/completions", "responses": "/v1/responses", "anthropic": "/v1/messages"}


def payload(proto, text):
    result = {"model": "demo", "stream": True}
    if proto == "responses":
        result["input"] = text
    else:
        result["messages"] = [{"role": "user", "content": text}]
    if proto == "anthropic":
        result["max_tokens"] = 128
    return result


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def call(self, proto, raw, *, gateway="litellm", headers=None, path=None, **options):
        seen, sent = [], []

        async def target(request):
            seen.append(request)
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  stream=httpx.ByteStream(b"data: stream\n\n"))

        with patch("httpx.AsyncHTTPTransport", return_value=httpx.MockTransport(target)):
            app = create_gateway(POLICY, gateway=gateway, base_url="https://test.invalid", model="demo",
                                 token="upstream", client_token="local", protocol=proto, **options)
        if headers is None:
            headers = ([(b"x-api-key", b"local"), (b"anthropic-version", b"2023-06-01")]
                       if proto == "anthropic" else [(b"authorization", b"Bearer local")])
        scope = {"type": "http", "method": "POST", "path": path or PATHS[proto],
                 "headers": [*headers, (b"content-type", b"application/json"), (b"cookie", b"x")]}
        if isinstance(raw, dict):
            raw = json.dumps(raw).encode()
        events = iter({"type": "http.request", "body": raw[i:i+1], "more_body": i+1 < len(raw)}
                      for i in range(len(raw)))

        async def receive():
            event = next(events, None)
            if event is not None:
                return event
            await asyncio.Event().wait()

        async def send(event):
            sent.append(event)

        await asyncio.wait_for(app(scope, receive, send), 3)
        status = sent[0]["status"]
        if status == 200:
            self.assertEqual(len(seen), 1)
            self.assertEqual(sent[1]["body"], b"data: stream\n\n")
        else:
            self.assertEqual(seen, [])
            self.assertNotIn("DEMO-", repr(sent))
        return status, seen

    async def test_one_fixed_route_and_fresh_credentials(self):
        for proto, path in PATHS.items():
            data = payload(proto, "clean")
            for gateway in ("litellm", "bifrost"):
                status, seen = await self.call(proto, data, gateway=gateway)
                self.assertEqual(status, 200)
                req = seen[0]
                prefix = "/anthropic" if proto == "anthropic" and gateway == "bifrost" else ""
                self.assertEqual(req.url.path, prefix + path)
                self.assertEqual(req.content, json.dumps(data).encode())
                self.assertNotIn("cookie", req.headers)
                self.assertNotIn("x-api-key", req.headers)
                if gateway == "bifrost":
                    self.assertEqual(req.headers["x-bf-vk"], "upstream")
                else:
                    self.assertEqual(req.headers["authorization"], "Bearer upstream")
                if proto == "anthropic":
                    self.assertEqual(req.headers["anthropic-version"], "2023-06-01")
            self.assertEqual((await self.call(proto, data, path="/other"))[0], 404)
            self.assertEqual((await self.call(proto, data, headers=[]))[0], 401)
            self.assertEqual((await self.call(proto, {**data, "model": "other"}))[0], 400)
            self.assertEqual((await self.call(proto, payload(proto, "DEMO-123456")))[0], 400)
            self.assertEqual((await self.call(proto, b'{"model":"demo","model":"demo","input":"ok"}'))[0], 400)
            self.assertEqual((await self.call(proto, data, max_body_bytes=4))[0], 413)
        for version in ([], [b"bad"], [b"2023-06-01"] * 2):
            headers = [(b"x-api-key", b"local")] + [(b"anthropic-version", v) for v in version]
            self.assertEqual((await self.call("anthropic", payload("anthropic", "ok"), headers=headers))[0], 400)

    async def test_rewrite_and_check_exact_snapshot(self):
        for proto in PATHS:
            async def check(data):
                self.assertEqual(data, payload(proto, "[removed]"))
                data["model"] = "mutated"
                return True

            status, seen = await self.call(proto, payload(proto, "DEMO-123456"),
                                           rewrite=lambda _: payload(proto, "[removed]"), allow_if=check)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(seen[0].content), payload(proto, "[removed]"))
            self.assertEqual(int(seen[0].headers["content-length"]), len(seen[0].content))
            for replacement in (payload(proto, "DEMO-123456"), {"model": "wrong"}, {"unknown": 42}):
                self.assertEqual((await self.call(proto, payload(proto, "safe"),
                                                  rewrite=lambda _: replacement))[0], 400)
            self.assertEqual((await self.call(proto, payload(proto, "safe"), allow_if=lambda _: False))[0], 403)

    async def test_invalid_private_hooks_fail_closed(self):
        def fail(_):
            raise RuntimeError("DEMO-123456")

        async def pending(_):
            await asyncio.Event().wait()

        for options, status in [
            ({"rewrite": fail}, 500), ({"allow_if": fail}, 500), ({"allow_if": lambda _: 1}, 500),
            ({"rewrite": lambda _: []}, 500), ({"allow_if": pending, "hook_timeout": 0.01}, 504),
            ({"rewrite": lambda _: payload("responses", "x"*500), "max_body_bytes": 128}, 413),
        ]:
            self.assertEqual((await self.call("responses", payload("responses", "ok"), **options))[0], status)


if __name__ == "__main__":
    unittest.main()
