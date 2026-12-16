"""A new user can install the public package and redact a split ID via both entry points."""
import importlib.metadata
import subprocess
import sys
import unittest
from pathlib import Path


class DistributionTests(unittest.TestCase):
    def test_package_opens_with_python_and_dispatch_contract(self):
        description = importlib.metadata.metadata("streamredact").get_payload()
        opening = "\n".join(description.splitlines()[:24])
        for term in ("from streamredact import Redactor", "r.push(", "r.finish()",
                     "ticket [ID] closed", "zero provider bytes", "entire request"):
            self.assertIn(term, opening)

        from streamredact import Redactor

        for suffix, expected in [(b" closed", b"[ID] closed"), (b"7", b"DEMO-1234567")]:
            data = b"DEMO-123456" + suffix
            for split in range(len(data) + 1):
                r = Redactor(patterns=[r"DEMO-[0-9]{6}\b"], replacement=b"[ID]")
                self.assertEqual(r.push(data[:split]) + r.push(data[split:]) + r.finish(), expected)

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
