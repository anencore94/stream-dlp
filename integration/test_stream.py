"""Verify the public incremental API against an installed streamredact wheel."""

import random
import unittest

from streamredact_native import Scan, Scanner


PATTERNS = [r"\bDEMO-[0-9]{6}\b", r"\xFF\x00", r"\xE2\x98\x83"]
PROXIMITY = [("account", "transfer", 3)]
WINDOW_BYTES = 16 * 1024


class StreamApiTests(unittest.TestCase):
    def assert_stream_matches(self, scanner, chunks, expected):
        self.assertEqual(scanner.scan_chunks(chunks), expected)
        self.assertEqual(scanner.scan_chunks([b"".join(chunks)]), expected)
        stream = scanner.scan()
        self.assertIsInstance(stream, Scan)
        for chunk in chunks:
            hit = stream.push(chunk)
            if hit is not None:
                self.assertEqual(hit, expected)
        self.assertEqual(stream.finish(), expected)

    def test_pinned_hits_across_chunks_and_byte_offsets(self):
        fixtures = [
            ([b"prefix demo-", b"123456!"], (0, 7, 18)),
            ([b"TRANSFER / acc", b"ount"], (3, 0, 18)),
            ([b"a\xff", b"\x00!"], (1, 1, 3)),
            ([b"\xe2", b"\x98", b"\x83"], (2, 0, 3)),
            (["계좌 ".encode(), b"DEMO-", b"123456!"], (0, 7, 18)),
            ([b"", b"ordinary", b"\x00"], None),
            ([b"demo-123456", b"x"], None),
            ([b"account   ", b" transfer"], None),
            ([], None),
        ]
        for reference in (False, True):
            scanner = Scanner(PATTERNS, PROXIMITY, reference=reference)
            for chunks, expected in fixtures:
                with self.subTest(reference=reference, chunks=chunks):
                    self.assert_stream_matches(scanner, chunks, expected)

    def test_rollover_and_final_hit(self):
        for reference in (False, True):
            with self.subTest(reference=reference):
                scanner = Scanner(PATTERNS, PROXIMITY, reference=reference)
                padding = b" " * (WINDOW_BYTES - 4)
                expected = (0, len(padding), len(padding) + 11)
                self.assert_stream_matches(scanner, [padding + b"DEMO", b"-123456x"], None)
                stream = scanner.scan()
                self.assertIsNone(stream.push(padding + b"DEMO"))
                self.assertEqual(stream.push(b"-123456!" + b" " * WINDOW_BYTES), expected)
                self.assertEqual(stream.push(b"\xff\x00"), expected)
                self.assertEqual(stream.push(b""), expected)
                self.assertEqual(stream.finish(), expected)

    def test_priority_uses_start_then_declaration_order(self):
        for reference in (False, True):
            scanner = Scanner([r"\bDEMO-[0-9]{6}\b", r"\bDEMO", "earlier"], [], reference=reference)
            with self.subTest(reference=reference):
                self.assert_stream_matches(scanner, [b"..DE", b"MO-123456!"], (0, 2, 13))
                self.assert_stream_matches(scanner, [b"early earlier DE", b"MO-123456!"], (2, 6, 13))

    def test_seeded_partitions_match_batch_across_windows(self):
        rng = random.Random(4489)
        fragments = [b"DEMO-123456!", b"account / transfer", b"account    transfer", b"\xff\x00", b"DEMO-123456x"]
        scanners = [Scanner(PATTERNS, PROXIMITY, reference=reference) for reference in (False, True)]
        for offset in (0, WINDOW_BYTES - 1, WINDOW_BYTES, WINDOW_BYTES * 2 + 137):
            for fragment in fragments:
                text = b" " * offset + fragment + b" " * (WINDOW_BYTES + 33)
                expected = scanners[1].scan_chunks([text])
                self.assertEqual(scanners[0].scan_chunks([text]), expected)
                for _ in range(5):
                    cuts = sorted({0, len(text), offset, *(rng.randrange(len(text)) for _ in range(32))})
                    chunks = [text[a:b] for a, b in zip(cuts, cuts[1:])]
                    with self.subTest(offset=offset, fragment=fragment, cuts=cuts):
                        for scanner in scanners:
                            self.assert_stream_matches(scanner, chunks, expected)

    def test_interleaved_sessions_own_policy_and_offsets(self):
        scanner = Scanner(PATTERNS, PROXIMITY)
        first = scanner.scan()
        second = scanner.scan()
        del scanner
        self.assertIsNone(first.push(b"prefix DEMO-"))
        self.assertIsNone(second.push(b"account / "))
        self.assertIn(first.push(b"123456!"), (None, (0, 7, 18)))
        self.assertEqual(first.finish(), (0, 7, 18))
        self.assertIsNone(second.push(b"transfer"))
        self.assertEqual(second.finish(), (3, 0, 18))

    def test_finish_consumes_sessions_with_or_without_a_hit(self):
        scanner = Scanner(PATTERNS, PROXIMITY)
        for chunks, expected in (([], None), ([b"demo-123456"], (0, 0, 11))):
            with self.subTest(chunks=chunks):
                scan = scanner.scan()
                for chunk in chunks:
                    scan.push(chunk)
                self.assertEqual(scan.finish(), expected)
                with self.assertRaises(RuntimeError):
                    scan.finish()
                with self.assertRaises(RuntimeError):
                    scan.push(b"more bytes")

    def test_rejected_chunk_does_not_change_session(self):
        scan = Scanner(PATTERNS, PROXIMITY).scan()
        scan.push(b"DEMO-")
        for invalid in ("123456", bytearray(b"123456"), memoryview(b"123456"), 123456, None):
            with self.subTest(value=invalid):
                with self.assertRaises(TypeError):
                    scan.push(invalid)
        scan.push(b"123456")
        self.assertEqual(scan.finish(), (0, 0, 11))


if __name__ == "__main__":
    unittest.main()
