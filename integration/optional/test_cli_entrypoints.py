"""First-run behavior for the module and installed command with no PATH lookup."""
from importlib.metadata import version
import os
from pathlib import Path
import shlex
import subprocess
import sys
import unittest

COMMANDS = ([sys.executable, "-I", "-m", "streamredact"],
            [str(Path(sys.executable).with_name("streamredact"))])


def call(command, *args, data=b""):
    return subprocess.run([*command, *args], input=data, capture_output=True, timeout=15,
                          env={**os.environ, "PATH": "", "COLUMNS": "80"})


class Entrypoints(unittest.TestCase):
    def test_identity_and_help(self):
        for command in COMMANDS:
            result = call(command, "--version")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.decode().strip(), f"streamredact {version('streamredact')}")
            self.assertEqual(result.stderr, b"")
            self.assertIn(b"evaluate --demo", call(command, "--help").stdout)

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
