"""Exercise exact receive boundaries, admission, spooling and replay without a socket."""
import json
from tempfile import SpooledTemporaryFile
import unittest
from unittest.mock import patch

from stream_dlp_adapter.ingress import ChatDlpIngress
from stream_dlp_adapter._chat_policy import inspect_messages
from stream_dlp_native import Scanner


SCANNER = Scanner([r"\bWHEEL-[0-9]{6}\b"], [])


async def exchange(chunks, *, method="POST", path="/v1/chat/completions", kind="http", headers=(), **options):
    events = iter({"type": "http.request", "body": part, "more_body": i + 1 < len(chunks)}
                  for i, part in enumerate(chunks))
    admitted, responses = [], []

    async def receive():
        return next(events)

    async def send(message):
        responses.append(message)

    async def downstream(scope, replay, send):
        if scope["type"] != "http":
            admitted.append((scope, replay is receive))
            return
        body = bytearray()
        while True:
            event = await replay()
            body.extend(event["body"])
            if not event["more_body"]:
                break
        admitted.append((scope, bytes(body)))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    scope = {"type": kind, "method": method, "path": path, "headers": list(headers)}
    await ChatDlpIngress(downstream, SCANNER, **options)(scope, receive, send)
    return admitted, responses


class IngressAsgiTests(unittest.IsolatedAsyncioTestCase):
    async def test_fallback_matches_parsed_policy_and_preserves_bytes(self):
        fixtures = [
            (br'{"messages":[{"content":"WHEEL-123456","con\u0074ent":"safe"}]}', "allow"),
            (b'{"messages":[{"content":"safe","content":"WHEEL-123456"}]}', "match"),
            (b'{"messages":[{"content":"WHEEL-123456"}], "messages":[]}', "allow"),
            (b'{"metadata":{"content":"WHEEL-123456"},"messages":[{"content":"safe"}],"tools":[]}', "allow"),
            (b'{"messages":[{"content":"safe"}],"tools":[{"type":"function"}]}', "unsupported"),
            (b'{"messages":[{"content":"safe", "extra":true}]}', "unsupported"),
            (b'{"messages":[{"content":"WHEEL-123456"}]', "unsupported"),
            (b'{"messages":[{"content":"WHEEL-123456"}]} trailing', "unsupported"),
            (b'{"messages":[{"content":"\xff"}]}', "unsupported"),
        ]
        for raw, intended in fixtures:
            with self.subTest(raw=raw):
                try:
                    parsed = json.loads(raw)
                    oracle = "match" if inspect_messages(parsed, SCANNER) else "allow"
                except (ValueError, UnicodeError):
                    oracle = "unsupported"
                self.assertEqual(oracle, intended)
                chunks = [raw[i:i + 1] for i in range(len(raw))]
                admitted, responses = await exchange([b"", *chunks, b""])
                if oracle == "allow":
                    self.assertEqual(admitted[0][1], raw)
                    self.assertEqual(responses[0]["status"], 200)
                else:
                    self.assertFalse(admitted)
                    self.assertEqual(responses[0]["status"], 400)
                    reason = b"Unsupported DLP input" if oracle == "unsupported" else b"Request matched DLP policy"
                    self.assertIn(reason, responses[1]["body"])

    async def test_rollover_replay_and_file_release(self):
        large = b'{"messages":[{"content":"' + b"plain" * 15000 + b'"}]}'
        spools = []

        class ObservedSpool(SpooledTemporaryFile):
            rolled = False

            def rollover(self):
                super().rollover()
                self.rolled = True

        def observe_new_spool(*args, **kwargs):
            spool = ObservedSpool(*args, **kwargs)
            spools.append(spool)
            return spool

        with patch("stream_dlp_adapter.ingress.SpooledTemporaryFile", observe_new_spool):
            for raw in (b'{"messages":[]}', large, large.replace(b'"}]}', b' WHEEL-123456"}]}')):
                with self.subTest(length=len(raw)):
                    admitted, responses = await exchange([raw[:31], raw[31:]], spool_memory_bytes=32)
                    self.assertTrue(spools[-1].closed)
                    self.assertEqual(spools[-1].rolled, len(raw) > 32)
                    if b"WHEEL" in raw:
                        self.assertFalse(admitted)
                        self.assertEqual(responses[0]["status"], 400)
                    else:
                        self.assertEqual(admitted[0][1], raw)

    async def test_default_spool_limit_counts_wire_bytes(self):
        limit = 1024 * 1024
        start, end = b'{"messages":[{"content":"', b'"}]}'
        rollovers = []

        class ObservedSpool(SpooledTemporaryFile):
            def rollover(self):
                rollovers.append(self.tell())
                super().rollover()

        with patch("stream_dlp_adapter.ingress.SpooledTemporaryFile", ObservedSpool):
            for size in (limit - 1, limit, limit + 1):
                with self.subTest(wire_bytes=size):
                    rollovers.clear()
                    raw = start + b"." * (size - len(start) - len(end)) + end
                    admitted, responses = await exchange([raw[:-1], raw[-1:]])
                    self.assertEqual(responses[0]["status"], 200)
                    self.assertEqual(admitted[0][1], raw)
                    self.assertEqual(rollovers, [limit] if size > limit else [])

    async def test_storage_is_released_before_downstream_response_finishes(self):
        raw = b'{"messages":[{"content":"' + b"x" * 70000 + b'"}]}'
        events = iter([{"type": "http.request", "body": raw}, {"type": "http.disconnect"}])
        spool = SpooledTemporaryFile(max_size=32)

        async def receive():
            return next(events)

        async def downstream(scope, replay, send):
            self.assertTrue((await replay())["more_body"])
            self.assertFalse((await replay())["more_body"])
            self.assertTrue(spool.closed)
            self.assertEqual((await replay())["type"], "http.disconnect")

        scope = {"type": "http", "method": "POST", "path": "/v1/chat/completions"}
        with patch("stream_dlp_adapter.ingress.SpooledTemporaryFile", return_value=spool):
            await ChatDlpIngress(downstream, SCANNER, spool_memory_bytes=32)(scope, receive, None)

    async def test_rewritten_length_and_headers_match_replayed_utf8(self):
        def rewrite(data):
            data["messages"][0]["content"] = "🌱"
            return data

        raw = b'{"messages":[{"content":"WHEEL-123456"}]}'
        original = [(b"x-correlation-id", b"test")]
        for framing in ((b"content-length", str(len(raw)).encode()), (b"transfer-encoding", b"chunked")):
            with self.subTest(framing=framing):
                admitted, responses = await exchange([raw], rewrite=rewrite, spool_memory_bytes=16,
                                                     headers=[*original, framing])
                self.assertEqual(responses[0]["status"], 200)
                scope, forwarded = admitted[0]
                self.assertEqual(json.loads(forwarded)["messages"][0]["content"], "🌱")
                self.assertEqual(dict(scope["headers"]), dict([*original, (b"content-length", str(len(forwarded)).encode())]))

    async def test_route_and_protocol_scope(self):
        for method, path in (("POST", "/v1/responses"), ("GET", "/v1/chat/completions")):
            admitted, _ = await exchange([b"unmodified"], method=method, path=path)
            self.assertEqual(admitted[0][1], b"unmodified")
        admitted, _ = await exchange([], kind="lifespan")
        self.assertTrue(admitted[0][1])
        admitted, responses = await exchange([b"non-identity"], headers=[(b"content-encoding", b"gzip")])
        self.assertFalse(admitted)
        self.assertEqual(responses[0]["status"], 415)


if __name__ == "__main__":
    unittest.main()
