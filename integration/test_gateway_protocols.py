"""A private hook can redact a request or veto it before the first upstream byte."""
import asyncio
import json
import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from streamredact_adapter.gateway import create_gateway
from streamredact_adapter.rules import load_agent_policy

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
    async def call(self, proto, raw, *, gateway="litellm", headers=None, path=None, audit=None, **options):
        seen, sent = [], []

        async def target(request):
            seen.append(request)
            if not json.loads(request.content).get("stream"):
                return httpx.Response(200, headers={"content-type": "application/json"},
                                      stream=httpx.ByteStream(b"{}"))
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  stream=httpx.ByteStream(b"data: stream\n\n"))

        with patch("httpx.AsyncHTTPTransport", return_value=httpx.MockTransport(target)):
            app = create_gateway(POLICY, gateway=gateway, base_url="https://test.invalid", model="demo",
                                 token="upstream", client_token="local", protocol=proto, **options)
        if audit:
            from streamredact_adapter.approval import audit_app
            app = audit_app(app, dict(revision="r7", bundle_sha256="0"*64, reviewer="risk",
                                     owner="ops", expires="2099-01-01"), proto, audit_file=audit)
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
            expected = b"data: stream\n\n" if json.loads(seen[0].content).get("stream") else b"{}"
            self.assertEqual(sent[1]["body"], expected)
        else:
            self.assertEqual(seen, [])
            self.assertNotIn("DEMO-", repr(sent))
        return status, seen

    async def test_audit_concurrent_routes_do_not_share_decisions(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "audit.jsonl"
            results = await asyncio.gather(*(self.call(proto, payload(proto, value), audit=path)
                                           for proto in PATHS for value in ("clean", "DEMO-123456")))
            self.assertEqual([status for status, _ in results], [200, 400] * 3)
            raw = path.read_text()
            self.assertNotIn("DEMO", raw)
            self.assertNotIn("Bearer", raw)
            rows = [json.loads(line) for line in raw.splitlines()]
            self.assertEqual(len({row["request_id"] for row in rows}), 6)
            self.assertEqual(len(rows), 9)
            for proto in PATHS:
                events = [r for r in rows if r["protocol"] == proto]
                self.assertEqual([r["request_id"] for r in events if r["event"] == "dispatch"],
                                 [r["request_id"] for r in events if r["decision"] == "accepted"])
            rows = [r for r in rows if r["event"] == "response_start"]
            for proto in PATHS:
                self.assertCountEqual([(r["decision"], r["rule_id"]) for r in rows if r["protocol"] == proto],
                                      [("accepted", None), ("blocked", "rule/0")])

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

    async def test_native_hooks_receive_exact_bytes_and_cannot_override_denials(self):
        for proto in PATHS:
            data = payload(proto, "clean")
            raw = json.dumps(data, indent=1).encode()
            hook = Mock()
            hook.rewrite.return_value = None
            hook.allow.return_value = True
            status, seen = await self.call(proto, raw, native_hook=hook)
            self.assertEqual(status, 200)
            self.assertEqual(seen[0].content, raw)
            hook.rewrite.assert_called_once_with(proto, raw)
            hook.allow.assert_called_once_with(proto, raw)

            # A private transform can create a match, including via JSON escapes.
            hook.reset_mock()
            hook.rewrite.return_value = json.dumps(payload(proto, "DEMO-123456")).encode().replace(
                b"DEMO", br"D\u0045MO")
            check = Mock(return_value=True)
            status, _ = await self.call(proto, raw, native_hook=hook, allow_if=check)
            self.assertEqual(status, 400)
            hook.allow.assert_not_called()
            check.assert_not_called()

    async def test_migrate_one_hook_at_a_time(self):
        operations = []
        snapshot = b'{ "model": "demo", "input": "[redacted]" }'

        def normalize(data):
            operations.append("normalize")
            return {"model": "demo", "input": data["prompt"]}

        def redact(protocol, raw):
            operations.append("redact")
            self.assertEqual(protocol, "responses")
            self.assertEqual(json.loads(raw), {"model": "demo", "input": "private"})
            return snapshot

        def veto(_, raw):
            operations.append("native_check")
            self.assertEqual(raw, snapshot)
            return True

        async def check(data):
            operations.append("python_check")
            self.assertEqual(data, json.loads(snapshot))
            data["input"] = "DEMO-123456"
            return True

        hook = Mock(rewrite=redact, allow=veto)
        status, seen = await self.call("responses", {"prompt": "private"}, native_hook=hook,
                                       rewrite=normalize, allow_if=check)
        self.assertEqual(status, 200)
        self.assertEqual(operations, ["normalize", "redact", "native_check", "python_check"])
        self.assertEqual(seen[0].content, snapshot)
        self.assertEqual(int(seen[0].headers["content-length"]), len(snapshot))

    async def test_native_failures_never_reach_transport(self):
        data = payload("responses", "safe")
        hook = Mock()
        for raw in (b'{"input":"ok","input":"shadow"}', b'[]', b'{"bad":NaN}', b'\xff'):
            self.assertEqual((await self.call("responses", raw, native_hook=hook))[0], 400)
        hook.rewrite.assert_not_called()
        for value, expected in (
            (b'{"model":"demo","model":"demo","input":"ok"}', 400),
            (b'{"model":"wrong","input":"ok"}', 400), (b"{}", 400), (b"\xff", 400),
            (b" " * 129, 413), (bytearray(b"{}"), 500), (True, 500),
        ):
            hook.rewrite.return_value = value
            self.assertEqual((await self.call("responses", data, native_hook=hook,
                                              max_body_bytes=128))[0], expected)
        hook.allow.assert_not_called()
        hook.rewrite.return_value = None
        for decision, expected in ((False, 403), (1, 500), (None, 500)):
            hook.allow.return_value = decision
            check = Mock(return_value=True)
            self.assertEqual((await self.call("responses", data, native_hook=hook, allow_if=check))[0], expected)
            check.assert_not_called()
        for stage in ("allow", "rewrite"):
            getattr(hook, stage).side_effect = RuntimeError("DEMO-123456")
            self.assertEqual((await self.call("responses", data, native_hook=hook))[0], 500)
        with self.assertRaises(TypeError):
            await self.call("responses", data, native_hook=object())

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
