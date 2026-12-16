"""A stalled uploader, gateway error or client disconnect must release its slot."""
import asyncio
import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from streamredact_adapter.gateway import create_gateway
from streamredact_adapter.rules import load_agent_policy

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
                                  max_in_flight=options.pop('max_in_flight', 1), **options)

    async def exchange(self, app, *, partial=False, disconnect=None, body=BODY):
        sent = []
        first = True

        async def receive():
            nonlocal first
            if first:
                first = False
                return {"type": "http.request", "body": body, "more_body": partial}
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

    async def test_audit_precedes_dispatch_and_records_pre_header_disconnect(self):
        from streamredact_adapter.approval import audit_app
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            called = asyncio.Event()

            async def target(request):
                self.assertEqual(json.loads(path.read_text())["event"], "dispatch")
                called.set()
                await asyncio.Event().wait()

            spec = dict(revision="r1", bundle_sha256="a"*64, owner="ops", reviewer="risk", expires="2099-01-01")
            app = audit_app(self.guard(target), spec, "chat", audit_file=path)
            self.assertEqual(await self.exchange(app, disconnect=called), [])
            events = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual([e["event"] for e in events], ["dispatch", "disconnect"])
            self.assertEqual(events[0]["request_id"], events[1]["request_id"])
            self.assertNotIn("safe", path.read_text())
            called.clear()
            with patch("streamredact_adapter.approval._append", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    await self.exchange(app)
            self.assertFalse(called.is_set())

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

    async def test_ordinary_slot_cannot_turn_into_an_unbounded_stream(self):
        async def target(request):
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  stream=httpx.ByteStream(b"data: private"))

        result = await self.exchange(self.guard(target))
        self.assertEqual(result[0]["status"], 502)
        self.assertNotIn("private", repr(result))

    async def test_default_reservation_under_live_sse_saturation(self):
        cycles = self.saturation_cycles()
        async with contextlib.aclosing(cycles):
            for _ in range(2):
                await anext(cycles)

    async def saturation_cycles(self):
        active = 0
        ready, stop = asyncio.Event(), asyncio.Event()

        class Events(httpx.AsyncByteStream):
            async def __aiter__(self):
                nonlocal active
                active += 1
                if active == 7:
                    ready.set()
                try:
                    yield b"data: hello\n\n"
                    await asyncio.Event().wait()
                finally:
                    active -= 1

        async def target(request):
            if json.loads(request.content).get("stream"):
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Events())
            return httpx.Response(200, headers={"content-type": "application/json"}, stream=httpx.ByteStream(b"{}"))

        streaming = json.dumps(dict(json.loads(BODY), stream=True)).encode()
        app = self.guard(target, max_in_flight=8)
        while True:
            ready.clear()
            stop.clear()
            jobs = [asyncio.create_task(self.exchange(app, body=streaming, disconnect=stop)) for _ in range(7)]
            await asyncio.wait_for(ready.wait(), 2)
            self.assertEqual((await self.exchange(app, body=streaming))[0]["status"], 429)
            self.assertEqual((await self.exchange(app))[0]["status"], 200)
            stop.set()
            await asyncio.gather(*jobs)
            self.assertEqual(active, 0)
            yield

    async def test_stream_reservation_and_deadline(self):
        ready = asyncio.Event()
        count = 0
        streaming = json.dumps(dict(json.loads(BODY), stream=True)).encode()

        async def target(request):
            nonlocal count
            if json.loads(request.content).get("stream"):
                count += 1
                if count == 8:
                    ready.set()
                await asyncio.Event().wait()
            return httpx.Response(200, headers={"content-type": "application/json"},
                                  stream=httpx.ByteStream(b"{}"))

        for invalid in ({"max_streams": 0}, {"max_streams": 2}, {"stream_timeout": float("nan")}):
            with self.assertRaises(ValueError):
                self.guard(target, **invalid)
        app = self.guard(target, max_in_flight=9, max_streams=8, stream_timeout=0.6)
        jobs = [asyncio.create_task(self.exchange(app, body=streaming)) for _ in range(8)]
        await asyncio.wait_for(ready.wait(), 1)
        self.assertEqual((await self.exchange(app, body=streaming))[0]["status"], 429)
        self.assertEqual((await self.exchange(app))[0]["status"], 200)
        denied = streaming.replace(b"safe", b"DEMO-123456")
        self.assertEqual((await self.exchange(app, body=denied))[0]["status"], 400)
        self.assertEqual(count, 8)
        for events in await asyncio.gather(*jobs):
            self.assertEqual(events[0]["status"], 504)
        self.assertEqual((await self.exchange(app, body=streaming))[0]["status"], 504)
        self.assertEqual(count, 9)

    async def test_deadline_after_headers_closes_source_and_restores_slot(self):
        closed = asyncio.Event()

        class Slow(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"data: partial\n\n"
                await asyncio.Event().wait()

            async def aclose(self):
                closed.set()

        async def target(request):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Slow())

        app = self.guard(target, stream_timeout=0.05, upload_timeout=0.05)
        with self.assertRaises(asyncio.TimeoutError):
            await self.exchange(app, body=json.dumps(dict(json.loads(BODY), stream=True)).encode())
        self.assertTrue(closed.is_set())
        self.assertEqual((await self.exchange(app, partial=True))[0]["status"], 408)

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
        task = asyncio.create_task(self.exchange(app, disconnect=disconnected,
                                                body=json.dumps(dict(json.loads(BODY), stream=True)).encode()))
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
