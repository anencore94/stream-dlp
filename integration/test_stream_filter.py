"""Public installed API and binary pipe contract."""
import subprocess
import sys
import unittest

from stream_dlp import Redactor, Scanner


class StreamFilter(unittest.TestCase):
    def test_every_split_and_eof(self):
        field = b"\xff DEMO-123456\x00 DEMO-12345"
        for i in range(len(field) + 1):
            r = Redactor(patterns=[r"DEMO-[0-9]{6}"])
            result = r.push(field[:i]) + r.push(b"") + r.push(field[i:])
            self.assertLessEqual(r.retained_bytes, 12)
            self.assertEqual(result + r.finish(), b"\xff \x00 DEMO-12345")
            with self.assertRaises(RuntimeError):
                r.finish()
            with self.assertRaises(RuntimeError):
                r.push(b"")

    def test_shared_policy_and_overlap(self):
        s = Scanner(["abc", "bcd"], [])
        a, b = s.redactor(), s.redactor()
        del s
        prefix = a.push(b" " * 128 + b"ab")
        self.assertTrue(prefix)
        self.assertEqual(b.push(b"ab") + b.finish(), b"ab")
        self.assertEqual(prefix + a.push(b"cd!") + a.finish(), b" " * 128 + b"!")

    def test_pipe(self):
        for args, status in [([], 2), (["--pattern", "["], 2), (["--pattern", "abc"], 0)]:
            result = subprocess.run(
                [sys.executable, "-I", "-m", "stream_dlp_adapter.cli", "redact", *args],
                input=b"\xff" * 65535 + b"abc\x00", capture_output=True, timeout=20,
            )
            self.assertEqual(result.returncode, status, result.stderr)
            self.assertEqual(result.stdout, b"" if status else b"\xff" * 65535 + b"\x00")


if __name__ == "__main__":
    unittest.main()
