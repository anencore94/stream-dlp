"""Check the async pre-dispatch boundary with the published Python package."""
import asyncio
from pathlib import Path
import runpy
import unittest
from unittest.mock import AsyncMock

from streamredact import Scanner

dispatch = runpy.run_path(str(Path(__file__).resolve().parents[2] /
                              "examples/streaming/async_dispatch.py"))["dispatch"]
policy = Scanner([r"DEMO-[0-9]{6}\b"])


async def stream(*parts):
    for part in parts:
        yield part


class Dispatch(unittest.IsolatedAsyncioTestCase):
    async def test_eof_boundary_and_near_miss_at_every_split(self):
        for raw, allowed in [(b"\xffDEMO-123456", False), (b"\xffDEMO-1234567", True), (b"", True)]:
            for i in range(len(raw) + 1):
                send = AsyncMock()
                parts = stream(raw[:i], b"", raw[i:])
                self.assertIs(await dispatch(parts, policy, send, max_bytes=len(raw)), allowed)
                if allowed:
                    send.assert_awaited_once_with(raw)
                else:
                    send.assert_not_called()

    async def test_maximum_body_and_overflow(self):
        send = AsyncMock()
        limit = 1024 * 1024
        prefix = b"." * (limit - 11)
        self.assertFalse(await dispatch(stream(prefix, b"DEMO-", b"123456"), policy, send))
        with self.assertRaises(ValueError):
            await dispatch(stream(prefix, b"DEMO-1234567"), policy, send)
        send.assert_not_called()
        self.assertTrue(await dispatch(stream(prefix, b"DEMO-12345X"), policy, send))
        send.assert_awaited_once_with(prefix + b"DEMO-12345X")

    async def test_no_dispatch_before_eof_or_on_source_failure(self):
        send = AsyncMock()

        async def broken(error):
            yield b"clean" * 1000
            send.assert_not_called()
            raise error

        for error in (ConnectionError, asyncio.CancelledError):
            with self.assertRaises(error):
                await dispatch(broken(error), policy, send)
        with self.assertRaises(TypeError):
            await dispatch(stream(bytearray(b"private")), policy, send)
        with self.assertRaises(ValueError):
            await dispatch(stream(b""), policy, send, max_bytes=-1)
        send.assert_not_called()

    async def test_final_hit_stops_reading_early(self):
        async def early_match():
            yield b"DEMO-123456 " + b"." * 65536
            self.fail("read after a final hit")

        send = AsyncMock()
        self.assertFalse(await dispatch(early_match(), policy, send))
        send.assert_not_called()

    async def test_send_failure_propagates_without_retry(self):
        send = AsyncMock(side_effect=ConnectionError)
        with self.assertRaises(ConnectionError):
            await dispatch(stream(b"safe"), policy, send)
        send.assert_awaited_once_with(b"safe")


if __name__ == "__main__":
    unittest.main()
