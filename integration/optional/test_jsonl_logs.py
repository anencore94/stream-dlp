"""Test the documented JSON Lines pipe with an installed package."""
import json
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples/streaming/jsonl_logs.py"
LIMIT = 65536


def run_pipe(data):
    with tempfile.TemporaryDirectory() as cwd:
        return subprocess.run([sys.executable, "-I", EXAMPLE], input=data,
                              capture_output=True, cwd=cwd, timeout=10)


def log(message):
    return json.dumps({"level": "info", "message": message}, ensure_ascii=False).encode()


class LogPipe(unittest.TestCase):
    def test_decode_before_filter_and_reset_per_record(self):
        data = b"\r\n".join([log("한🙂 DEMO-123456\nnext").replace(b"-1", b"-\\u0031"),
                               log("DEMO-"), log("123456"), log("DEMO-1234567"), log("demo-123456")])
        result = run_pipe(data)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        self.assertEqual(result.stdout, b"".join(log(text) + b"\n" for text in
                         ["한🙂 [ID]\nnext", "DEMO-", "123456", "DEMO-1234567", "[ID]"]))

    def test_invalid_record_stops_before_forwarding_it_or_later_lines(self):
        for invalid in [b'{"message":"private"', b"\xffprivate", b"null", b"",
                        b'{"level":"info","message":"private","message":"other"}',
                        b'{"level":"other","message":"private"}',
                        b'{"level":"info","message":42}',
                        b'{"level":"info","message":"ok","extra":"private"}',
                        b'{"level":"info","message":"\\ud800"}']:
            result = run_pipe(log("DEMO-123456") + b"\n" + invalid + b"\n" + log("later"))
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, log("[ID]") + b"\n")
            self.assertEqual(result.stderr, b"Line 2 is not a valid UTF-8 log record.\n")

    def test_short_writes_drain_the_complete_record(self):
        write_record = runpy.run_path(str(EXAMPLE))["write_record"]
        expected = log("한🙂 [ID]") + b"\n"
        received = bytearray()

        def short_write(fd, data):
            self.assertEqual(fd, 123)
            received.extend(data[:3])
            return min(len(data), 3)

        with patch("os.write", short_write):
            write_record(123, expected)
        self.assertEqual(received, expected)
        with patch("os.write", return_value=0), self.assertRaises(OSError):
            write_record(123, expected)

    @unittest.skipUnless(os.name == "posix", "requires POSIX socket descriptors")
    def test_closed_and_stalled_receivers(self):
        for closed in (True, False):
            for flags in ([], ["-u"]):
                sink, peer = socket.socketpair()
                with self.subTest(closed=closed, flags=flags), sink, peer:
                    if closed:
                        peer.close()
                    else:
                        sink.setblocking(False)
                        sink.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8192)
                        with self.assertRaises(BlockingIOError):
                            for _ in range(256):
                                sink.send(b"." * 4096)
                    result = subprocess.run(
                        [sys.executable, "-I", *flags, EXAMPLE], input=log("private"),
                        stdout=sink, stderr=subprocess.PIPE, timeout=10)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertEqual(result.stderr, b"Log stream stopped after an I/O error.\n")

    def test_byte_limit_includes_newline(self):
        exact = log("🙂").ljust(LIMIT - 1) + b"\n"
        self.assertEqual(run_pipe(exact).stdout, log("🙂") + b"\n")
        oversized = run_pipe(b" " + exact)
        self.assertEqual((oversized.returncode, oversized.stdout), (2, b""))
        self.assertIn(b"65536", oversized.stderr)


if __name__ == "__main__":
    unittest.main()
