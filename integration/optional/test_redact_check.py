"""Exercise preflight through the candidate console script without closing stdin."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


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

    def test_actionable_errors(self):
        self.assertIn(b"--pattern", self.check(status=2))
        self.assertIn(b"128", self.check("--pattern", "a", "--replacement", "🙂" * 33, status=2))
        self.assertIn(b"bounded", self.check("--pattern", "private.*", status=2))
        self.check("--count", "--pattern", "a", status=2)


if __name__ == "__main__":
    unittest.main()
