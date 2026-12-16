"""A reviewer pins one route to the exact sources used during evaluation."""
import io
import json
import sys
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import date
from pathlib import Path
from unittest.mock import patch

from stream_dlp_adapter.approval import audit_app, load_approved


class ApprovalTests(unittest.IsolatedAsyncioTestCase):
    def test_bundle_and_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, policy, approval = root / "private", root / "rules", root / "review"
            source.write_bytes(b"a" * 90)
            policy.write_text(json.dumps({"dlp_code_files": [str(source)]}))
            output = subprocess.check_output(
                [sys.executable, "-I", "-m", "stream_dlp_adapter.cli", "evaluate", "--policy",
                 policy, "-", "--evidence"], input=b'{"expect":"allow","result":"public"}\n')
            self.assertNotIn(b"private", output)
            report = json.loads(output)
            self.assertEqual(report["reference_count"], 1)
            spec = dict(owner="ops", reviewer="risk", revision="r1", routes=["chat"],
                        expires="2099-01-01", bundle_sha256=report["bundle_sha256"])
            for update in ({"reviewer": "OPS"}, {"routes": ["responses"]}, {"revision": ""},
                           {"expires": "2000-01-01"}, {"extra": "foo"}, {"bundle_sha256": "0"*64}):
                approval.write_text(json.dumps(spec | update))
                with self.assertRaises(ValueError):
                    load_approved(policy, approval, "chat")
            approval.write_text(json.dumps(spec))
            load_approved(policy, approval, "chat")
            source.write_bytes(b"b" * 90)
            with self.assertRaises(ValueError):
                load_approved(policy, approval, "chat")

    async def test_expired_rejects_before_read_and_omits_payload(self):
        async def forbidden(*args):
            self.fail("expired policy reached the application")

        async def send(event):
            pass

        async def denied(scope, receive, send):
            await send({"type": "http.response.start", "status": 400, "headers": [(b"x", b"private")]})

        spec = dict(revision="r1", bundle_sha256="a"*64, expires="2027-01-01")
        for day, app, expected in [(date(2026, 12, 31), denied, 400), (date(2027, 1, 1), forbidden, 503)]:
            output = io.StringIO()
            with patch("stream_dlp_adapter.approval.today", return_value=day), redirect_stderr(output):
                await audit_app(app, spec, "chat")({"type": "http"}, forbidden, send)
            self.assertEqual(json.loads(output.getvalue())["status"], expected)
            self.assertNotIn("private", output.getvalue())


if __name__ == "__main__":
    unittest.main()
