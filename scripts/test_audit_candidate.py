"""Exercise path checks without a network or native build."""
import os
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

check = runpy.run_path(str(Path(__file__).with_name("audit-candidate.py")))["check_build_paths"]


class BuildPaths(unittest.TestCase):
    def test_external_cargo_cache_and_temporary_paths(self):
        with patch.dict(os.environ, {"CARGO_HOME": "/opt/shared cache"}):
            for path in (b"/private/tmp/fixture/src/lib.rs",
                         b"/opt/shared cache/registry/src/index/crate/src/lib.rs"):
                with self.subTest(path=path), self.assertRaises(ValueError) as error:
                    check({"module.so": b"\0" + path + b"\0"})
                self.assertEqual(str(error.exception), "unmapped host path found in module.so")

    def test_remapped_and_relative_paths(self):
        with patch.dict(os.environ, {"CARGO_HOME": "/opt/shared cache"}):
            check({"module.so": b"/build/tmp/registry/src/file.rs\0src/lib.rs\0/build/home/"})


if __name__ == "__main__":
    unittest.main()
