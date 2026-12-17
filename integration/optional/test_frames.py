"""Exercise the binary frame example against the installed Python wheel."""
from pathlib import Path
import runpy
from struct import pack
import unittest
from zlib import crc32

from streamredact import Scanner

example = runpy.run_path(str(Path(__file__).resolve().parents[2] / "examples/streaming/frames.py"))
forward = example["forward_frames"]
redact = example["filter_frames"]
policy = Scanner([r"DEMO-[0-9]{6}\b"])


def wire(data):
    return pack(">I", len(data)) + data + pack(">I", crc32(data))


class FramedRequests(unittest.TestCase):
    def test_all_splits_and_separate_requests(self):
        safe = wire(b"") + wire(b"DEMO-") + wire(b"123456") + wire(b"DEMO-1234567")
        denied = wire(b"\xffDEMO-123456")
        raw = safe + denied + wire(b"later")
        for split in range(len(raw) + 1):
            parts = [raw[:split], b"", memoryview(raw)[split:]]
            sent = []
            with self.assertRaisesRegex(PermissionError, "^frame denied$"):
                forward(parts, policy, sent.append)
            self.assertEqual(b"".join(sent), safe)
            self.assertEqual(b"".join(redact(parts, policy)), safe + wire(b"\xff[ID]") + wire(b"later"))

    def test_late_match_in_maximum_frame_prevents_any_send_or_next_read(self):
        def chunks():
            raw = wire(b"DEMO-123456".rjust(65536, b"."))
            for n in range(0, len(raw), 17):
                yield raw[n:n+17]
            self.fail("read after denial")
        sent = []
        with self.assertRaises(PermissionError):
            forward(chunks(), policy, sent.append)
        self.assertEqual(sent, [])

    def test_invalid_frame_emits_nothing_in_both_modes(self):
        valid = wire(b"private")
        invalid = [valid[:i] for i in range(1, len(valid))]
        invalid += [pack(">I", 65537), valid[:-1] + bytes([valid[-1] ^ 1])]
        for data in invalid:
            sent = []
            with self.assertRaises(ValueError):
                forward([data], policy, sent.append)
            with self.assertRaises(ValueError):
                sent.extend(redact([data], policy))
            self.assertEqual(sent, [])

    def test_marker_expansion_cannot_overflow_frame(self):
        with self.assertRaisesRegex(ValueError, "frame too large"):
            next(redact([wire(b"x" * 16385)], Scanner(["x"])))


if __name__ == "__main__":
    unittest.main()
