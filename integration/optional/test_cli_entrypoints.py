"""First-run behavior for the module and installed command with no PATH lookup."""
from importlib.metadata import version
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

COMMANDS = ([sys.executable, "-I", "-m", "streamredact"],
            [str(Path(sys.executable).with_name("streamredact"))])


def call(command, *args, data=b""):
    return subprocess.run([*command, *args], input=data, capture_output=True, timeout=15,
                          env={**os.environ, "PATH": "", "COLUMNS": "80"})


class Entrypoints(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "requires POSIX pipe errors")
    def test_closed_reader_preserves_cli_error_and_exit_code(self):
        for command in (*COMMANDS, [sys.executable, "-I", "-u", "-m", "streamredact"]):
            with self.subTest(command=command):
                reader, writer = os.pipe()
                os.close(reader)
                with os.fdopen(writer, "wb") as sink:
                    result = subprocess.run(
                        [*command, "redact", "--pattern", "abc", "--count"],
                        input=b"xyz", stdout=sink, stderr=subprocess.PIPE, timeout=10,
                    )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stderr, b"redact stopped after an I/O error\n")

    def test_identity_and_help(self):
        for command in COMMANDS:
            result = call(command, "--version")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.decode().strip(), f"streamredact {version('streamredact')}")
            self.assertEqual(result.stderr, b"")
            self.assertIn(b"evaluate --demo", call(command, "--help").stdout)

    def test_one_policy_from_preflight_to_binary_pipe_and_sdk(self):
        import json
        from streamredact import load_redaction_policy, redact_chunks

        patterns = [r"DEMO-[0-9]{6}\b"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample rules.json"
            path.write_text(json.dumps({"dlp_patterns": patterns}), encoding="utf-8")
            policy = load_redaction_policy(path)
            args = ["redact", "--policy", str(path), "--replacement", "[ID]"]
            checked = call(COMMANDS[0], *args, "--check")
            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertEqual(checked.stdout, b"")
            for raw, expected, groups in [
                (b"\xffDEMO-123456\x00DEMO-123456", b"\xff[ID]\x00[ID]", 2),
                (b"DEMO-1234567", b"DEMO-1234567", 0),
            ]:
                result = call(COMMANDS[1], *args, "--count", data=raw)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)
                self.assertEqual(json.loads(result.stderr), {"groups": groups})
                for i in range(len(raw)+1):
                    parts = [raw[:i], raw[i:]]
                    output = redact_chunks(parts, policy=policy, replacement=b"[ID]")
                    self.assertEqual(b"".join(output), result.stdout)
                    sent = []
                    if policy.scan_chunks(parts) is None:
                        sent.append(raw)
                    self.assertEqual(sent, [] if groups else [raw])

    def test_copyable_help_with_binary_pipe_and_invalid_rule(self):
        for command in COMMANDS:
            help_text = call(command, "redact", "--help").stdout.decode()
            example = next(line.strip() for line in help_text.splitlines() if "printf " in line)
            pipe, args = example.split(" | ")
            self.assertEqual(shlex.split(pipe), ["printf", "DEMO-123456!"])
            prefix = ["python", "-m", "streamredact"] if command == COMMANDS[0] else ["streamredact"]
            self.assertEqual(shlex.split(args)[:len(prefix)], prefix)
            result = call(command, *shlex.split(args)[len(prefix):], "--count", data=b"\xffDEMO-123456!\x00")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, b"\xff[ID]!\x00")
            self.assertEqual(result.stderr.strip(), b'{"groups": 1}')
            failed = call(command, "redact", "--pattern", "[", data=b"private")
            self.assertEqual(failed.returncode, 2)
            self.assertEqual(failed.stdout, b"")
            self.assertNotIn(b"private", failed.stderr)


if __name__ == "__main__":
    unittest.main()
