"""A host submits ordered fragments or a full Chat tool transcript before egress."""

import concurrent.futures
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from streamredact_adapter.agent import AgentPolicy
from streamredact_adapter.gateway import create_gateway
from streamredact_adapter.rules import load_agent_policy
from streamredact_adapter.sessions import SessionGuard
from streamredact_native import Scanner

SCANNER = Scanner([r"\bDEMO-[0-9]{6}\b"], [])


class TurnTests(unittest.TestCase):
    def test_every_split_and_small_storage(self):
        secret = b"DEMO-123456"
        for i in range(1, len(secret)):
            scan = SCANNER.turn_scan()
            self.assertFalse(scan.inspect(b"x" * 50000 + b" " + secret[:i]))
            self.assertLessEqual(scan.retained_bytes, 12)
            self.assertTrue(scan.inspect(secret[i:]))
            self.assertTrue(scan.inspect(secret[i:]))
            self.assertFalse(scan.inspect(b"OK"))

    def test_order_isolation_capacity_and_expiry(self):
        guard = SessionGuard(SCANNER, ttl=10, capacity=2)
        with patch("streamredact_adapter.sessions.time.monotonic", return_value=10) as clock:
            self.assertFalse(guard.inspect("a", "same", 0, b"DEMO-123"))
            self.assertFalse(guard.inspect("b", "same", 0, b"456"))
            with self.assertRaises(BufferError):
                guard.inspect("a", "other", 0, b"456")
            for seq in (0, 2):
                with self.assertRaises(ValueError):
                    guard.inspect("a", "same", seq, b"different")
            clock.return_value = 12
            self.assertTrue(guard.inspect("a", "same", 1, b"456"))
            self.assertTrue(guard.inspect("a", "same", 1, b"456"))
            clock.return_value = 20
            with self.assertRaises(ValueError):
                guard.inspect("b", "same", 1, b"new")
            self.assertFalse(guard.inspect("a", "other", 0, b"456"))
            self.assertTrue(guard.inspect("a", "same", 2, b"456"))
            guard.close("a", "same")
            self.assertFalse(guard.inspect("a", "same", 0, b"456"))

    def test_concurrent_retries_count_once(self):
        guard = SessionGuard(Scanner(["abcd"], []))
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: guard.inspect("a", "s", 0, b"ab"), range(32)))
            self.assertEqual(results, [False] * 32)
            results = list(pool.map(lambda _: guard.inspect("a", "s", 1, b"cd"), range(32)))
            self.assertEqual(results, [True] * 32)

    def test_signals_accumulate_only_on_accepted_turns(self):
        guard = SessionGuard(SCANNER, signals=["postal=", "birth=", "occupation="], threshold=3)
        for turn, text in enumerate([b"postal=A", b"postal=B", b"birth=2000"]):
            self.assertFalse(guard.inspect("a", "chat", turn, text))
        self.assertTrue(guard.inspect("a", "chat", 3, b"occupation=research"))
        self.assertFalse(guard.inspect("a", "chat", 4, b"ordinary"))
        self.assertFalse(guard.inspect("b", "chat", 0, b"occupation=research"))
        self.assertTrue(guard.inspect("b", "chat", 1, b"birth=2000 DEMO-123456"))
        self.assertFalse(guard.inspect("b", "chat", 2, b"postal=A"))

    def test_config_limits(self):
        for opts in ({"ttl": float("inf")}, {"capacity": 0}, {"signals": ["a", "a"], "threshold": 2},
                     {"signals": ["a"]}, {"threshold": 1}):
            with self.assertRaises(ValueError):
                SessionGuard(SCANNER, **opts)
        with self.assertRaises(ValueError):
            SessionGuard(SCANNER).inspect("", "s", 0, b"ok")


class TranscriptTests(unittest.IsolatedAsyncioTestCase):
    async def test_gateway_joins_only_this_requests_user_and_tool_fields(self):
        seen = []

        async def target(request):
            seen.append(request.content)
            return httpx.Response(200, headers={"content-type": "application/json"}, stream=httpx.ByteStream(b"{}"))

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.json"
            path.write_text(json.dumps({"dlp_patterns": [r"\bDEMO-[0-9]{6}\b", "지금송금해"],
                                        "dlp_normalize": True, "dlp_cross_turn": True}))
            policy = load_agent_policy(path)
        opts = dict(gateway="litellm", model="demo", token="private", client_token="local",
                    base_url="https://gateway.test")
        with self.assertRaises(ValueError):
            create_gateway(policy, protocol="responses", **opts)
        with patch("httpx.AsyncHTTPTransport", return_value=httpx.MockTransport(target)):
            app = create_gateway(policy, **opts)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                     headers={"authorization": "Bearer local"}) as client:
            for a, b, expected in [("DEMO-12", "3456", 400), ("지금 송", "금해", 400),
                                   ("DEMO-12", "345", 200), ("6", "ok", 200)]:
                data = {"model": "demo", "messages": [
                    {"role": "user", "content": [{"type": "text", "text": a}]},
                    {"role": "assistant", "content": "ignored separator"},
                    {"role": "tool", "tool_call_id": "id", "content": b}]}
                self.assertFalse(AgentPolicy(SCANNER).inspect(data))
                response = await client.post("/v1/chat/completions", json=data)
                self.assertEqual(response.status_code, expected)
        self.assertEqual(len(seen), 2)
        self.assertEqual(json.loads(seen[-1]), data)


if __name__ == "__main__":
    unittest.main()
