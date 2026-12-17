"""Compile the complete README programs outside the workspace against crates.io."""
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class RustQuickstarts(unittest.TestCase):
    def test_published_crate(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            binaries = project / "src" / "bin"
            binaries.mkdir(parents=True)
            (project / "Cargo.toml").write_text(
                '[package]\nname = "guide-check"\nversion = "0.0.0"\nedition = "2024"\n'
                '[dependencies]\nstreamredact = "=0.2.2"\n', encoding="utf-8")
            for name, programs in [("CRATE.md", ["quickstart"]), ("README.md", ["excerpt", "scan"])]:
                guide = (ROOT / name).read_text(encoding="utf-8")
                blocks = re.findall(r"^```rust\n(.*?)^```$", guide, re.M | re.S)
                self.assertEqual(len(blocks), len(programs), name)
                for program, code in zip(programs, blocks):
                    (binaries / f"{program}.rs").write_text(code, encoding="utf-8")
            for program in ("quickstart", "excerpt", "scan"):
                with self.subTest(program=program):
                    result = subprocess.run(["cargo", "run", "--quiet", "--bin", program],
                                            cwd=project, stdout=subprocess.PIPE, check=True, timeout=180)
                    expected = b"ticket [ID] closed\n" if program == "quickstart" else b""
                    self.assertEqual(result.stdout, expected)


if __name__ == "__main__":
    unittest.main()
