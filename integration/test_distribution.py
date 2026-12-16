"""A new user can install the public package and redact a split ID via both entry points."""
import importlib.metadata
import subprocess
import sys
import unittest
from pathlib import Path


class DistributionTests(unittest.TestCase):
    def test_public_api_and_console_agree(self):
        from streamredact import Redactor

        dist = importlib.metadata.distribution("streamredact")
        self.assertEqual(dist.metadata["Name"], "streamredact")
        scripts = {ep.name for ep in dist.entry_points if ep.group == "console_scripts"}
        self.assertEqual(scripts, {"streamredact", "streamredact-gateway", "streamredact-tool-hook"})
        pattern = r"DEMO-[0-9]{6}"
        redactor = Redactor(patterns=[pattern])
        data = redactor.push(b"ticket DEMO-12") + redactor.push(b"3456 closed") + redactor.finish()
        self.assertEqual(data, b"ticket  closed")
        cli = Path(sys.executable).with_name("streamredact")
        run = subprocess.run([cli, "redact", "--pattern", pattern], input=b"ticket DEMO-123456 closed",
                             check=True, capture_output=True)
        self.assertEqual(run.stdout, data)


if __name__ == "__main__":
    unittest.main()
