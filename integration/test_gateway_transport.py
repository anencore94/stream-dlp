"""A stalled uploader, gateway error or client disconnect must release its slot."""
import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from stream_dlp_adapter.gateway import create_gateway
from stream_dlp_adapter.rules import load_agent_policy

BODY = json.dumps({"model": "demo", "messages": [{"role": "user", "content": "safe"}]}).encode()
SCOPE = {"type": "http", "path": "/v1/chat/completions", "method": "POST", "headers": [
    (b"content-type", b"application/json"), (b"authorization", b"Bearer local"),
    (b"cookie", b"private"), (b"x-bf-vk", b"forged"), (b"x-api-key", b"client"),
]}


class TransportTests(unittest.IsolatedAsyncioTestCase):
    def guard(self, handler, **options):
        policy = load_agent_policy(Path(__file__).with_name("gateway-policy.json"))
        with patch("httpx.AsyncHTTPTransport", return_value=httpx.MockTransport(handler)):
            return create_gateway(policy, gateway="bifrost", base_url="https://gateway.test",
                                  model="demo", token="operator", client_token="local",
                                  max_in_flight=1, **options)

    async def exchange(self, app, *, partial=False, disconnect=None):
        sent = []
        first = True

        async def receive():
            nonlocal first
            if first:
                first = False
                return {"type": "http.request", "body": BODY, "more_body": partial}
            await (disconnect or asyncio.Event()).wait()
            return {"type": "http.disconnect"}

        async def send(event):
            sent.append(event)

        await asyncio.wait_for(app(SCOPE, receive, send), 3)
        return sent

    async def test_upload_deadline_releases_slot_without_sending(self):
        seen = []

        async def target(request):
            seen.append(request)
            return httpx.Response(200, headers={"content-type": "application/json"},
                                  stream=httpx.ByteStream(b'{"ok":true}'))

        app = self.guard(target, upload_timeout=0.04)
        self.assertEqual((await self.exchange(app, partial=True))[0]["status"], 408)
        self.assertEqual(seen, [])
        self.assertEqual((await self.exchange(app))[0]["status"], 200)
        self.assertEqual(len(seen), 1)
        self.assertEqual(str(seen[0].url), "https://gateway.test/v1/chat/completions")
        self.assertEqual(seen[0].headers["x-bf-vk"], "operator")
        for name in ("cookie", "authorization", "x-api-key"):
            self.assertNotIn(name, seen[0].headers)

    async def test_disconnect_cancels_pending_private_check(self):
        checking, closed = asyncio.Event(), asyncio.Event()
        calls = []

        async def check(data):
            checking.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()

        async def target(request):
            calls.append(request)

        app = self.guard(target, allow_if=check)
        self.assertEqual(await self.exchange(app, disconnect=checking), [])
        self.assertTrue(closed.is_set())
        self.assertEqual(calls, [])

    async def test_redirects_errors_and_cookies_stay_local(self):
        for status in (307, 401, 500):
            calls = []

            async def target(request, calls=calls, status=status):
                calls.append(request)
                return httpx.Response(status, headers={"location": "https://elsewhere.test",
                                                       "set-cookie": "data=private"}, content=b"private")

            events = await self.exchange(self.guard(target))
            self.assertEqual(events[0]["status"], 401 if status == 401 else 502)
            self.assertEqual(len(calls), 1)
            self.assertNotIn("private", repr(events))
            self.assertNotIn("elsewhere", repr(events))

    async def test_disconnect_cancels_stream_and_releases_capacity(self):
        ready, disconnected, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

        class HeldStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"data: first\n\n"
                ready.set()
                await asyncio.Event().wait()

            async def aclose(self):
                closed.set()

        async def target(request):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=HeldStream())

        app = self.guard(target, upload_timeout=0.05)
        task = asyncio.create_task(self.exchange(app, disconnect=disconnected))
        await asyncio.wait_for(ready.wait(), 1)
        await asyncio.sleep(0.08)
        self.assertFalse(task.done())
        self.assertEqual((await self.exchange(app))[0]["status"], 429)
        disconnected.set()
        self.assertEqual((await task)[1]["body"], b"data: first\n\n")
        self.assertTrue(closed.is_set())
        self.assertEqual((await self.exchange(app, partial=True))[0]["status"], 408)


if __name__ == "__main__":
    unittest.main()
