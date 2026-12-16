"""A local text client must never see a rejected prefix or trigger a privacy retry."""

import asyncio
import json
import unittest
from unittest.mock import patch

import httpx

from streamredact_adapter.agent import AgentPolicy
from streamredact_adapter.gateway import create_gateway
from streamredact_native import Scanner

POLICY = AgentPolicy(Scanner([r"DEMO-[0-9]{6}", "지금송금해"], []), normalize=True)
SCOPE = {"type": "http", "method": "POST", "path": "/v1/chat/completions", "headers": [
    (b"authorization", b"Bearer client"), (b"content-type", b"application/json")]}
FALLBACK = dict(quality_patterns=["(?u:[ぁ-ゖァ-ヺ])"], fallback_base_url="https://second.test",
                fallback_token="alternative")
SECRET = b"private-prefix"


def event(delta, reason=None):
    value = {"id": "unsafe-id", "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
    return b"data: " + json.dumps(value, ensure_ascii=False).encode() + b"\r\n\r\n"


def sse(*parts):
    return (b": ping\n\n" + b"".join(event({"content": p}) for p in parts)
            + event({}, "stop") + b"data: [DONE]\n\n")


def completion(text):
    return json.dumps({"id": "unsafe-id", "choices": [{"index": 0, "finish_reason": "stop",
        "message": {"role": "assistant", "content": text}}]}).encode()


class Stream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            if callable(chunk):
                await chunk()
            else:
                yield chunk

    async def aclose(self):
        self.closed = True


def reply(raw, *, streaming=True):
    return httpx.Response(200, headers={"content-type": "text/event-stream" if streaming else "application/json"},
                          stream=raw if isinstance(raw, Stream) else Stream([raw]))


class GuardTests(unittest.IsolatedAsyncioTestCase):
    def guard(self, *replies, **options):
        self.calls = []
        responses = iter(replies)

        async def handler(request):
            self.calls.append(request)
            return next(responses)

        options = {"gateway": "litellm", "inspect_output": True, **options}
        with patch("httpx.AsyncHTTPTransport", return_value=httpx.MockTransport(handler)):
            return create_gateway(POLICY, model="demo", base_url="https://first.test",
                                  client_token="client", token="primary", **options)

    async def request(self, app, *, streaming=True, disconnect=None):
        self.sent = []
        payload = {"model": "demo", "stream": streaming, "stream_options": {"include_usage": True},
                   "messages": [{"role": "user", "content": [{"type": "text", "text": "안녕"}]}]}
        if not streaming:
            del payload["stream_options"]
        first = True

        async def receive():
            nonlocal first
            if first:
                first = False
                return {"type": "http.request", "body": json.dumps(payload).encode()}
            await (disconnect or asyncio.Event()).wait()
            return {"type": "http.disconnect"}

        async def send(message):
            self.sent.append(message)

        await asyncio.wait_for(app(SCOPE, receive, send), 3)
        if disconnect:
            self.assertEqual(self.sent, [])
            return
        self.assertEqual([m["type"] for m in self.sent], ["http.response.start", "http.response.body"])
        return self.sent[0]["status"], self.sent[1]["body"]

    async def test_byte_fragments_usage_and_json(self):
        usage = (b'data: {"choices":[],"usage":{"prompt_tokens":2,"completion_tokens":1,'
                 b'"total_tokens":3,"extra":"unsafe"}}\n\n')
        raw = sse("환율", " 안내").replace(b"data: [DONE]", usage + b"data: [DONE]")
        app = self.guard(reply(Stream([bytes([v]) for v in raw])), reply(completion("안내"), streaming=False))
        status, body = await self.request(app)
        self.assertEqual(status, 200)
        self.assertTrue(body.endswith(b"data: [DONE]\n\n"))
        self.assertIn("환율 안내".encode(), body)
        self.assertEqual(json.loads(body.split(b"\n\n")[2][6:])["usage"]["total_tokens"], 3)
        self.assertNotIn(b"unsafe", body)
        status, body = await self.request(app, streaming=False)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["choices"][0]["message"]["content"], "안내")
        self.assertNotIn(b"unsafe-id", body)

    async def test_single_lf_frame_and_fragmented_parser_agree(self):
        for parts in (["quotes: \" / \\ ", "한글\n🙂"], ["DEMO-12", "3456"]):
            raw = sse(*parts).replace(b"\r\n", b"\n")
            frames = [frame + b"\n\n" for frame in raw.split(b"\n\n")[:-1]]
            for chunks in (frames, [raw], [raw[i:i+7] for i in range(0, len(raw), 7)]):
                status, body = await self.request(self.guard(reply(Stream(chunks))))
                if parts[0].startswith("DEMO"):
                    self.assertEqual(status, 403)
                    self.assertNotIn(b"DEMO", body)
                else:
                    self.assertEqual(status, 200)
                    msg = json.loads(body.split(b"\n\n")[0][6:])
                    self.assertEqual(msg["choices"][0]["delta"]["content"], "".join(parts))

    async def test_final_delta_denial_precedes_quality_and_sends_no_prefix(self):
        async def before_last():
            self.assertEqual(self.sent, [])

        for parts in (("지금 송", "\u200b금해"), ("DEMO-123", "456"), ("지금ᄉ", "ᅩᆼ금해")):
            raw = sse("private-prefix テスト", *parts)
            raw = raw.replace(b"456", br"45\u0036")
            split = raw.index(b"data:", raw.index(b"data:", raw.index(b"data:") + 1) + 1)
            stream = Stream([raw[:split], before_last, raw[split:]])
            status, body = await self.request(self.guard(reply(stream), **FALLBACK))
            self.assertEqual(status, 403)
            self.assertNotIn(SECRET, body)
            self.assertTrue(stream.closed)
            self.assertEqual(len(self.calls), 1)

    async def test_json_embedded_escape_and_json_quality(self):
        for text, expected in [(r'{"a":"DEMO-12345\u0036"}', 403), ("テスト", 502)]:
            app = self.guard(reply(completion(text), streaming=False), quality_patterns=["(?u:テ)"])
            self.assertEqual((await self.request(app, streaming=False))[0], expected)
            self.assertEqual(len(self.calls), 1)

    async def test_invalid_or_excessive_stream_cannot_retry(self):
        raw = sse("private-prefix テスト")
        for invalid in (raw[:-2], raw + raw, raw.replace(b"[DONE]", b"{}"), b"data: [DONE]\n\n",
                        raw.replace(b'"index": 0', b'"index": 0, "index": 0'), raw.replace(b"stop", b"tool_calls"),
                        event({"tool_calls": []}) + raw, event({"reasoning_content": "x"}) + raw,
                        raw.replace(b"private", b"\xff"), raw.replace(b"data: ", b"event: unexpected\ndata: ")):
            status, body = await self.request(self.guard(reply(invalid), **FALLBACK))
            self.assertEqual(status, 502)
            self.assertNotIn(SECRET, body)
            self.assertEqual(len(self.calls), 1)
        for response in (reply(raw), reply(completion("ok"), streaming=False), httpx.Response(401)):
            status, _ = await self.request(self.guard(response, max_response_bytes=8, **FALLBACK))
            self.assertIn(status, (401, 502))
            self.assertEqual(len(self.calls), 1)

    async def test_cooldown_and_same_verified_snapshot(self):
        edits = []

        def rewrite(data):
            edits.append(1)
            data["max_completion_tokens"] = 10
            return data

        app = self.guard(reply(sse("private-prefix テ", "スト")), reply(sse("safe")),
                         reply(sse("safe")), reply(sse("back")), rewrite=rewrite, **FALLBACK)
        with patch("streamredact_adapter.gateway.monotonic", return_value=100) as clock:
            status, result = await self.request(app)
            self.assertEqual(status, 200)
            self.assertIn(b"safe", result)
            self.assertNotIn(SECRET, result)
            self.assertEqual(edits, [1])
            self.assertEqual(self.calls[0].content, self.calls[1].content)
            self.assertIn(b"max_completion_tokens", self.calls[0].content)
            await self.request(app)
            clock.return_value = 130
            await self.request(app)
        self.assertEqual([r.url.host for r in self.calls], ["first.test", "second.test", "second.test", "first.test"])
        self.assertEqual([r.headers["authorization"] for r in self.calls],
                         ["Bearer primary", "Bearer alternative", "Bearer alternative", "Bearer primary"])

    async def test_exhaustion_and_no_third_attempt(self):
        app = self.guard(reply(sse("テ")), reply(sse("テ")), gateway="bifrost", **FALLBACK)
        self.assertEqual((await self.request(app))[0], 502)
        self.assertEqual((await self.request(app))[0], 503)
        self.assertEqual([r.headers["x-bf-vk"] for r in self.calls], ["primary", "alternative"])
        self.assertFalse(any("authorization" in r.headers for r in self.calls))

    async def test_timeout_and_disconnect_close_and_release(self):
        for disconnect in (None, asyncio.Event()):
            async def pause():
                if disconnect:
                    disconnect.set()
                await asyncio.Event().wait()

            stream = Stream([event({"content": "private-prefix"}), pause])
            app = self.guard(reply(stream), reply(sse("ok")), response_timeout=0.08, max_in_flight=1, **FALLBACK)
            result = await self.request(app, disconnect=disconnect)
            if disconnect is None:
                self.assertEqual(result[0], 504)
                self.assertNotIn(SECRET, result[1])
            self.assertTrue(stream.closed)
            self.assertEqual(len(self.calls), 1)
            self.assertEqual((await self.request(app))[0], 200)

    def test_explicit_configuration(self):
        for options in ({"inspect_output": False, **FALLBACK}, {"protocol": "responses"},
                        {"fallback_base_url": "https://second.test"}, {"max_response_bytes": 0},
                        {"response_timeout": float("nan")}, {"cooldown_seconds": -1},
                        {**FALLBACK, "fallback_token": "primary"},
                        {**FALLBACK, "fallback_base_url": "https://FIRST.test:443"}):
            with self.assertRaises(ValueError):
                self.guard(**options)


if __name__ == "__main__":
    unittest.main()
