"""Public installed API and binary pipe contract."""
import io
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from streamredact import Redactor, Scanner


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

    def test_marker_boundary_buffers_and_presets(self):
        s = Scanner(["ab", "bc", "xy"])
        r = s.redactor(replacement=b"[X]")
        src = bytearray(b"\xffa")
        prefix = r.push(memoryview(src))
        src[:] = b"zz"
        self.assertEqual(prefix + r.push(bytearray(b"bcxy!")) + r.finish(), b"\xff[X][X]!")
        self.assertEqual((r.retained_bytes, r.replacements), (0, 2))
        r = Redactor(presets=["pii-kr"])
        self.assertEqual(r.push(b"010-1234-5678") + r.finish(), b"")
        self.assertIsNone(r.replacements)
        with self.assertRaises(ValueError):
            Redactor(["a"], replacement=b"x" * 129)
        with self.assertRaises(ValueError):
            Scanner(presets=["unknown"])

    def test_cli_marker_case_and_failure(self):
        cmd = [sys.executable, "-I", "-m", "streamredact_adapter.cli", "redact", "--pattern", "(?-i:ABC)"]
        result = subprocess.run(cmd + ["--replacement", "[ID]"], input=b"abc ABC", capture_output=True)
        self.assertEqual(result.stdout, b"abc [ID]")
        self.assertEqual(result.returncode, 0)

    def test_count_without_changing_deleted_bytes(self):
        policy = Scanner(["abc", "bcd", "xy"])
        raw = b"!abcdxyxy."
        for i in range(len(raw)+1):
            stream = policy.redactor(count=True)
            self.assertEqual(stream.push(raw[:i]) + stream.push(raw[i:]) + stream.finish(), b"!.")
            self.assertEqual(stream.replacements, 3)
        clean = Redactor(["abc"], count=True)
        self.assertEqual(clean.finish(), b"")
        self.assertEqual(clean.replacements, 0)
        cmd = [sys.executable, "-I", "-m", "streamredact_adapter.cli", "redact", "--count", "--pattern", "xy"]
        result = subprocess.run(cmd, input=raw, capture_output=True, check=True)
        self.assertEqual(result.stdout, b"!abcd.")
        self.assertEqual(result.stderr.strip(), b'{"groups": 2}')

    def test_cli_short_writes_across_marker_and_eof(self):
        from streamredact_adapter.cli import main

        class ShortSink(io.BytesIO):
            def write(self, data):
                return super().write(data[:3])

        source = io.BytesIO(b"safe-" * 20 + b"DEMO-123456!DEMO-")
        sink, errors = ShortSink(), io.StringIO()
        with patch("sys.stdin", SimpleNamespace(buffer=source)):
            code = main(["redact", "--pattern", "DEMO-[0-9]{6}", "--replacement", "[ID]", "--count"],
                        out=SimpleNamespace(buffer=sink), err=errors)
        self.assertEqual(code, 0)
        self.assertEqual(sink.getvalue(), b"safe-" * 20 + b"[ID]!DEMO-")
        self.assertEqual(errors.getvalue(), '{"groups": 1}\n')

    def test_cli_stalled_io_never_reports_success(self):
        from streamredact_adapter.cli import main

        for invalid in (None, 0, -1, True, 999999):
            with self.subTest(write=invalid):
                source = io.BytesIO(b"private" * 10000)
                sink = SimpleNamespace(write=lambda data: invalid, flush=lambda: None)
                errors = io.StringIO()
                with patch("sys.stdin", SimpleNamespace(buffer=source)):
                    code = main(["redact", "--pattern", "abc", "--count"],
                                out=SimpleNamespace(buffer=sink), err=errors)
                self.assertEqual(code, 2)
                self.assertEqual(errors.getvalue(), "redact stopped after an I/O error\n")
                self.assertEqual(source.tell(), 65536)

        stalled = SimpleNamespace(read1=lambda size: None)
        errors = io.StringIO()
        with patch("sys.stdin", SimpleNamespace(buffer=stalled)):
            code = main(["redact", "--pattern", "abc", "--count"],
                        out=SimpleNamespace(buffer=io.BytesIO()), err=errors)
        self.assertEqual(code, 2)
        self.assertEqual(errors.getvalue(), "redact stopped after an I/O error\n")

    def test_pipe(self):
        for args, status in [([], 2), (["--pattern", "["], 2), (["--pattern", "abc"], 0)]:
            result = subprocess.run(
                [sys.executable, "-I", "-m", "streamredact_adapter.cli", "redact", *args],
                input=b"\xff" * 65535 + b"abc\x00", capture_output=True, timeout=20,
            )
            self.assertEqual(result.returncode, status, result.stderr)
            self.assertEqual(result.stdout, b"" if status else b"\xff" * 65535 + b"\x00")


if __name__ == "__main__":
    unittest.main()
