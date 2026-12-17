"""Run the public first-use examples from a trusted checkout against an installed wheel."""
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def run_local(*args, data=b""):
    with tempfile.TemporaryDirectory() as work:
        return subprocess.run(args, input=data, capture_output=True, check=True, cwd=work,
                              timeout=20).stdout


class Quickstarts(unittest.TestCase):
    def test_python(self):
        for name in ("README.md", "bindings/python/README.md", "README.agent.md"):
            with self.subTest(guide=name):
                guide = (ROOT / name).read_text(encoding="utf-8")
                self.assertIn(f"pip install 'streamredact=={version('streamredact')}'", guide)
                blocks = re.findall(r"^```python\n(.*?)^```$", guide, re.M | re.S)
                if name == "README.agent.md":
                    self.assertGreaterEqual(len(blocks), 2)
                    code = "\n".join(blocks[:2]) + "\nassert sent == [b'ticket DEMO-1234567 closed']"
                    expected = b""
                else:
                    code = blocks[0]
                    expected = b"ticket [ID] closed\n"
                self.assertEqual(run_local(sys.executable, "-I", "-c", code), expected)

    def test_pipe(self):
        guide = (ROOT / "README.md").read_text(encoding="utf-8")
        example = next(line for line in guide.splitlines() if line.startswith("printf "))
        source, command = example.split(" | ")
        self.assertEqual(shlex.split(source), ["printf", "ticket DEMO-123456 closed"])
        cli, *args = shlex.split(command)
        self.assertEqual(cli, "streamredact")
        binary = Path(sys.executable).with_name(cli)
        self.assertEqual(run_local(binary, *args, data=b"ticket DEMO-123456 closed"), b"ticket  closed")
        self.assertEqual(run_local(binary, *args, data=b"DEMO-1234567"), b"DEMO-1234567")

    def test_recipes(self):
        output = run_local(sys.executable, "-I", ROOT / "examples/streaming/recipes.py")
        self.assertIn(b"0 calls, 0 bytes sent", output)
        self.assertIn(b"1 call, 12 bytes sent", output)
        self.assertTrue(output.endswith(b"5 examples passed\n"))


if __name__ == "__main__":
    unittest.main()
