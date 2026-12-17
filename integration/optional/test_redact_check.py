"""Exercise preflight through the candidate console script without closing stdin."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from streamredact import load_redaction_policy
from streamredact_adapter.findings import read_policy


class CheckRedaction(unittest.TestCase):
    def check(self, *args, status=0):
        cli = Path(sys.executable).with_name("streamredact")
        with tempfile.TemporaryFile() as source:
            source.write(b"private input")
            source.seek(0)
            result = subprocess.run([cli, "redact", "--check", *args], stdin=source,
                                    capture_output=True, timeout=10)
            self.assertEqual(source.tell(), 0)
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertNotIn(b"private", result.stderr)
        return result.stderr

    def test_inline_policy_and_presets(self):
        self.assertIn(b"valid", self.check("--pattern", "private", "--replacement", "[ID]"))
        self.check("--preset", "pii-kr")
        with tempfile.TemporaryDirectory() as folder:
            policy = Path(folder) / "rules.json"
            policy.write_text('{"dlp_patterns":["private"]}')
            self.check("--policy", policy)
            self.check("--policy", policy, "--pattern", "private", status=2)
            policy.write_text('{"dlp_patterns":["private"],"typo":true}')
            self.check("--policy", policy, status=2)

    def test_sdk_and_cli_reject_the_same_policy_without_echoing_it(self):
        with tempfile.TemporaryDirectory() as folder:
            policy = Path(folder) / "private.json"
            for raw in [b'{}', b'{"dlp_patterns":["private.*"]}', b'{"dlp_presets":["private"]}',
                        b'{"dlp_code_files":["private"]}', b'{"dlp_patterns":[],"dlp_patterns":["private"]}',
                        b'{"dlp_patterns":["private"],"dlp_luhn":[true]}', b' ' * (1024 * 1024 + 1)]:
                policy.write_bytes(raw)
                with self.assertRaises(ValueError) as ctx:
                    load_redaction_policy(str(policy))
                self.assertEqual(self.check("--policy", policy, status=2).decode().strip(), str(ctx.exception))

    def test_policy_read_is_bounded(self):
        with patch.object(Path, "open") as opened:
            read = opened.return_value.__enter__.return_value.read
            read.return_value = b"{}"
            self.assertEqual(read_policy("private.json"), {})
            read.assert_called_once_with(1024 * 1024 + 1)

    def test_policy_file_diagnostics(self):
        with tempfile.TemporaryDirectory() as folder:
            policy = Path(folder) / "private.json"
            self.assertIn(b"read", self.check("--policy", policy, status=2))
            for raw, hint in [
                (b"private\xff", b"UTF-8"),
                (b'{"private":', b"JSON"),
                (b'{"private":1,"private":2}', b"duplicate"),
                (b'["private"]', b"object"),
            ]:
                policy.write_bytes(raw)
                self.assertIn(hint, self.check("--policy", policy, status=2))
            exact = b'{"dlp_patterns":["private"]}'.ljust(1024 * 1024)
            policy.write_bytes(exact)
            self.check("--policy", policy)
            policy.write_bytes(exact + b" ")
            self.assertIn(b"1 MiB", self.check("--policy", policy, status=2))

    def test_actionable_errors(self):
        self.assertIn(b"--pattern", self.check(status=2))
        self.assertIn(b"128", self.check("--pattern", "a", "--replacement", "🙂" * 33, status=2))
        self.assertIn(b"bounded", self.check("--pattern", "private.*", status=2))
        self.check("--count", "--pattern", "a", status=2)


if __name__ == "__main__":
    unittest.main()
