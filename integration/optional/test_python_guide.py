"""Run trusted checkout examples with an isolated, installed candidate."""
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

GUIDE = (Path(__file__).resolve().parents[2] / "bindings/python/README.md").read_text(encoding="utf-8")


def section(title):
    return GUIDE.split("\n## " + title + "\n", 1)[1].split("\n## ", 1)[0]


def run(folder, *args, data=b""):
    return subprocess.run([sys.executable, "-I", *args], input=data, capture_output=True,
                          check=True, cwd=folder, timeout=15).stdout


class PackageGuide(unittest.TestCase):
    def test_standalone_sections(self):
        # Blocks in the same section build on one another. Each section starts fresh.
        for title, count in [
            ("Local agents and cross-turn inputs", 1),
            ("Scan bytes in Python", 2),
            ("Guard a tool call and its result", 2),
            ("Filter an iterable in a source build", 2),
        ]:
            with self.subTest(title=title), tempfile.TemporaryDirectory() as folder:
                blocks = re.findall(r"^```python\n(.*?)^```$", section(title), re.M | re.S)
                self.assertEqual(len(blocks), count)
                self.assertEqual(run(folder, "-c", "\n".join(blocks)), b"")

    def test_same_json_in_check_pipe_and_python(self):
        text = section("Share one JSON policy between the CLI and Python (source build)")
        policy, = re.findall(r"^```json\n(.*?)^```$", text, re.M | re.S)
        code, = re.findall(r"^```python\n(.*?)^```$", text, re.M | re.S)
        command, = re.findall(r"`(python -m streamredact redact [^`]+)`", text)
        args = shlex.split(command)[1:]
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "rules.json").write_text(policy, encoding="utf-8")
            self.assertEqual(run(folder, *args), b"")
            args.remove("--check")
            output = run(folder, *args, "--replacement", "[ID]",
                         data=b"ticket DEMO-123456 closed DEMO-1234567")
            self.assertEqual(output, b"ticket [ID] closed DEMO-1234567")
            self.assertEqual(run(folder, "-c", code), b"")


if __name__ == "__main__":
    unittest.main()
