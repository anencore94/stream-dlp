"""Exercise exact receive boundaries, admission, spooling and replay without a socket."""
import asyncio
import json
from tempfile import SpooledTemporaryFile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

from streamredact_adapter.ingress import ChatDlpIngress
from streamredact_adapter.agent import AgentPolicy
from streamredact_adapter._chat_policy import inspect_messages
from streamredact_native import Scanner


SCANNER = Scanner([r"\bWHEEL-[0-9]{6}\b"], [])


async def exchange(chunks, *, method="POST", path="/v1/chat/completions", kind="http", headers=(), scanner=SCANNER, **options):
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
    await ChatDlpIngress(downstream, scanner, **options)(scope, receive, send)
    return admitted, responses


class IngressAsgiTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_policy_rejects_ambiguous_or_unrecognized_envelopes(self):
        policy = AgentPolicy(SCANNER)
        for raw in (b'{"messages":[{"role":"unknown","content":"safe"}]}',
                    b'{"messages":[{"role":"user","content":"WHEEL-123456","content":"safe"}]}',
                    b'{"messages":[{"role":"tool","content":"missing id"}]}'):
            admitted, responses = await exchange([raw[:7], raw[7:]], scanner=policy)
            self.assertFalse(admitted)
            self.assertEqual(responses[0]["status"], 400)
            self.assertNotIn(b"WHEEL-123456", responses[1]["body"])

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

        with patch("streamredact_adapter.ingress.SpooledTemporaryFile", observe_new_spool):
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

        with patch("streamredact_adapter.ingress.SpooledTemporaryFile", ObservedSpool):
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
        with patch("streamredact_adapter.ingress.SpooledTemporaryFile", return_value=spool):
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



class IngressLimitTests(unittest.IsolatedAsyncioTestCase):
    scope = {"type": "http", "method": "POST", "path": "/v1/chat/completions"}
    clean = b'{"messages":[{"content":"hello"}]}'

    def test_limit_configuration(self):
        for setting in ("max_in_flight", "max_body_bytes", "spool_memory_bytes"):
            for invalid in (-1, 0, True, False, 1.5, float("nan"), float("inf"), "1"):
                with self.subTest(setting=setting, invalid=invalid), self.assertRaises(ValueError):
                    ChatDlpIngress(None, SCANNER, **{setting: invalid})

    async def test_known_oversize_rejected_before_opening_or_reading(self):
        for values in ((b"257",), (b"00257", b"257"), (b"257, 00257",), (b"9" * 8000,)):
            with self.subTest(values=values), patch(
                "streamredact_adapter.ingress.SpooledTemporaryFile", side_effect=AssertionError("opened spool")
            ):
                admitted, responses = await exchange([], max_body_bytes=256,
                                                     headers=[(b"content-length", v) for v in values])
                self.assertFalse(admitted)
                self.assertEqual(responses[0]["status"], 413)

    async def test_actual_bytes_checked_when_header_absent_low_or_ambiguous(self):
        raw = self.clean
        limit = len(raw)
        for headers in ([], [(b"content-length", b"1")],
                        [(b"content-length", b"999"), (b"content-length", b"1")],
                        [(b"content-length", b"999,x")], [(b"content-length", b"+999")],
                        [(b"transfer-encoding", b"chunked"), (b"content-length", b"999")]):
            with self.subTest(headers=headers):
                allowed, responses = await exchange([raw], headers=headers, max_body_bytes=limit)
                self.assertEqual((responses[0]["status"], allowed[0][1]), (200, raw))
                scanner = Mock(wraps=SCANNER)
                session = Mock(wraps=SCANNER.chat_stream())
                scanner.chat_stream.return_value = session
                # The extra byte would also cause a rollover if written.
                with patch.object(SpooledTemporaryFile, "rollover", side_effect=AssertionError("spooled excess")):
                    admitted, responses = await exchange([raw, b" "], headers=headers, scanner=scanner,
                                                         max_body_bytes=limit, spool_memory_bytes=limit)
                self.assertEqual(session.push.call_args_list, [call(raw)])
                self.assertFalse(admitted)
                self.assertEqual(responses[0]["status"], 413)

    async def test_rewrite_that_cannot_be_utf8_json_is_denied(self):
        for wire in (br'{"messages":[{"content":"\udfff"}]}', b'{"messages":[],"metadata":NaN}'):
            with self.subTest(wire=wire):
                admitted, responses = await exchange([wire], rewrite=lambda obj: obj)
                self.assertFalse(admitted)
                self.assertEqual(responses[0]["status"], 400)
                self.assertIn(b"Unsupported DLP input", responses[1]["body"])

    async def test_serialized_rewrite_obeys_byte_limit(self):
        def rewrite(data):
            data["messages"][0]["content"] = "🌱" * 20
            return data
        size = len(json.dumps(rewrite(json.loads(self.clean)), ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8"))
        admitted, responses = await exchange([self.clean], max_body_bytes=size - 1, rewrite=rewrite)
        self.assertFalse(admitted)
        self.assertEqual(responses[0]["status"], 413)
        admitted, responses = await exchange([self.clean], max_body_bytes=size, rewrite=rewrite)
        self.assertEqual((responses[0]["status"], len(admitted[0][1])), (200, size))

    async def test_busy_gate_skips_receive_and_recovers_after_request_exits(self):
        for failure in ("disconnect", "cancel", "error"):
            with self.subTest(failure=failure):
                app = AsyncMock()
                gate = ChatDlpIngress(app, SCANNER, max_in_flight=1)
                started = asyncio.Event()
                final_event = asyncio.get_running_loop().create_future()

                async def receive():
                    started.set()
                    return await final_event

                task = asyncio.create_task(gate(self.scope, receive, AsyncMock()))
                await asyncio.wait_for(started.wait(), timeout=5)
                reject = AsyncMock()
                await gate(self.scope, AsyncMock(side_effect=AssertionError("read excess request")), reject)
                self.assertEqual(reject.await_args_list[0].args[0]["status"], 429)
                if failure == "disconnect":
                    final_event.set_result({"type": "http.disconnect"})
                    await task
                elif failure == "cancel":
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                else:
                    final_event.set_exception(OSError("upload failed"))
                    with self.assertRaises(OSError):
                        await task
                app.assert_not_awaited()
                await gate(self.scope, AsyncMock(return_value={"type": "http.request", "body": self.clean}), AsyncMock())
                app.assert_awaited_once()

    async def test_slot_released_for_deny_unread_body_and_downstream_exception(self):
        app = AsyncMock(side_effect=[None, RuntimeError("downstream failed"), None])
        gate = ChatDlpIngress(app, SCANNER, max_in_flight=1, max_body_bytes=64)
        denied = [(b'{"messages":[{"content":"WHEEL-123456"}]}', 400), (b"[" * 65, 413), (b"invalid", 400)]
        for body, status in denied:
            send = AsyncMock()
            await gate(self.scope, AsyncMock(return_value={"type": "http.request", "body": body}), send)
            self.assertEqual(send.await_args_list[0].args[0]["status"], status)
        app.assert_not_awaited()
        receive = AsyncMock(return_value={"type": "http.request", "body": self.clean})
        await gate(self.scope, receive, AsyncMock())  # The app returns without reading.
        with self.assertRaisesRegex(RuntimeError, "downstream failed"):
            await gate(self.scope, receive, AsyncMock())
        await gate(self.scope, receive, AsyncMock())
        self.assertEqual(app.await_count, 3)

    async def test_slot_released_when_replay_finishes_during_long_response(self):
        first_consumed = asyncio.Event()
        finish_response = asyncio.Event()
        async def downstream(scope, receive, send):
            event = await receive()
            self.assertEqual(event, {"type": "http.request", "body": self.clean, "more_body": False})
            if not first_consumed.is_set():
                first_consumed.set()
                await finish_response.wait()
            await send({"type": "http.response.start", "status": 200})

        gate = ChatDlpIngress(downstream, SCANNER, max_in_flight=1)
        receive = AsyncMock(return_value={"type": "http.request", "body": self.clean})
        first = asyncio.create_task(gate(self.scope, receive, AsyncMock()))
        try:
            await asyncio.wait_for(first_consumed.wait(), timeout=5)
            send = AsyncMock()
            await gate(self.scope, receive, send)
            self.assertEqual(send.await_args.args[0]["status"], 200)
            self.assertFalse(first.done())
        finally:
            finish_response.set()
            await first

    async def test_cancel_keeps_slot_and_file_until_disk_worker_exits(self):
        started = asyncio.Event()
        finish_write = threading.Event()
        loop = asyncio.get_running_loop()
        files = []
        class PausedSpool(SpooledTemporaryFile):
            def write(self, value):
                files.append(self)
                loop.call_soon_threadsafe(started.set)
                if not finish_write.wait(timeout=5):
                    raise TimeoutError("write never resumed")
                return super().write(value)

        app = AsyncMock()
        gate = ChatDlpIngress(app, SCANNER, spool_memory_bytes=1, max_in_flight=1)
        receive = AsyncMock(return_value={"type": "http.request", "body": self.clean})
        with patch("streamredact_adapter.ingress.SpooledTemporaryFile", PausedSpool):
            task = asyncio.create_task(gate(self.scope, receive, AsyncMock()))
            try:
                await asyncio.wait_for(started.wait(), timeout=5)
                for _ in range(2):
                    task.cancel()
                    await asyncio.sleep(0)
                send = AsyncMock()
                await gate(self.scope, AsyncMock(side_effect=AssertionError("busy slot")), send)
                self.assertEqual(send.await_args_list[0].args[0]["status"], 429)
                self.assertFalse(files[0].closed)
            finally:
                finish_write.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertTrue(files[0].closed)
        await gate(self.scope, receive, AsyncMock())
        app.assert_awaited_once()

if __name__ == "__main__":
    unittest.main()
