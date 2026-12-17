"""One logical byte field per iterator, including EOF and upstream failures."""
import asyncio
import unittest

from streamredact import Scanner, redact_chunks, redact_chunks_async

POLICY = Scanner([r"DEMO-[0-9]{6}\b"])
RAW = b"\xff ticket DEMO-123456 closed DEMO-12"


async def as_async(parts):
    for part in parts:
        yield part


class Iterators(unittest.IsolatedAsyncioTestCase):
    async def test_every_split_and_eof(self):
        for marker in (None, b"[ID]"):
            expected = RAW.replace(b"DEMO-123456", marker or b"")
            for cut in range(len(RAW) + 1):
                chunks = [memoryview(RAW[:cut]), b"", bytearray(RAW[cut:])]
                sync = list(redact_chunks(chunks, policy=POLICY, replacement=marker))
                asynchronous = [piece async for piece in redact_chunks_async(
                    as_async(chunks), policy=POLICY, replacement=marker)]
                self.assertEqual(sync, asynchronous)
                self.assertTrue(all(sync))
                self.assertEqual(b"".join(sync), expected)

    async def test_independent_fields_and_empty_output(self):
        for data, expected in (([], b""), ([b"DEMO-123456"], b""),
                               ([b"DEMO-12"], b"DEMO-12"), ([b"3456"], b"3456")):
            self.assertEqual(b"".join(redact_chunks(data, policy=POLICY)), expected)
            pieces = [x async for x in redact_chunks_async(as_async(data), policy=POLICY)]
            self.assertEqual(b"".join(pieces), expected)
            self.assertTrue(all(pieces))

    async def test_consumers_control_reads(self):
        reads = []
        def source():
            reads.append(1)
            yield b"ready " * 100
            reads.append(2)
            yield b"later"

        stream = redact_chunks(source(), policy=POLICY)
        self.assertFalse(reads)
        self.assertTrue(next(stream))
        self.assertEqual(reads, [1])
        reads.clear()
        other = redact_chunks_async(as_async(source()), policy=POLICY)
        self.assertTrue(await anext(other))
        self.assertEqual(reads, [1])

    async def test_interrupted_source_never_flushes_pending_prefix(self):
        def broken():
            yield b"DEMO-12"
            raise OSError("interrupted")

        delivered = []
        with self.assertRaises(OSError):
            delivered.extend(redact_chunks(broken(), policy=POLICY))
        self.assertEqual(delivered, [])

        async def cancelled():
            yield b"DEMO-12"
            raise asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            async for data in redact_chunks_async(cancelled(), policy=POLICY):
                delivered.append(data)
        self.assertEqual(delivered, [])

    async def test_bad_marker_fails_before_reading(self):
        def unreadable():
            raise AssertionError("source was consumed")
            yield b""

        with self.assertRaises(ValueError):
            list(redact_chunks(unreadable(), policy=POLICY, replacement=b"x" * 129))
        with self.assertRaises(ValueError):
            await anext(redact_chunks_async(as_async(unreadable()), policy=POLICY, replacement=b"x" * 129))


if __name__ == "__main__":
    unittest.main()
