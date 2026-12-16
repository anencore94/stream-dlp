"""A reviewer pins one route to the exact sources used during evaluation."""
import io
import importlib.util
import json
import sys
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import date
from pathlib import Path
from unittest.mock import patch

from streamredact_adapter.approval import audit_app, load_approved


class ApprovalTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "signed approval extra required")
    def test_bundle_and_approval(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, policy, approval = root / "private", root / "rules", root / "review"
            source.write_bytes(b"a" * 90)
            policy.write_text(json.dumps({"dlp_code_files": [str(source)]}))
            output = subprocess.check_output(
                [sys.executable, "-I", "-m", "streamredact_adapter.cli", "evaluate", "--policy",
                 policy, "-", "--evidence"], input=b'{"expect":"allow","result":"public"}\n')
            self.assertNotIn(b"private", output)
            report = json.loads(output)
            self.assertEqual(report["reference_count"], 1)
            spec = dict(owner="ops", reviewer="risk", revision="r1", routes=["chat"],
                        expires="2099-01-01", bundle_sha256=report["bundle_sha256"])
            signer = Ed25519PrivateKey.generate()
            keys = root / "trusted"
            keys.write_text(json.dumps({"risk": signer.public_key().public_bytes_raw().hex()}))

            def sign(value):
                raw = json.dumps(value).encode()
                approval.write_bytes(raw)
                (root / "review.sig").write_bytes(signer.sign(raw))

            for update in ({"reviewer": "OPS"}, {"routes": ["responses"]}, {"revision": ""},
                           {"expires": "2000-01-01"}, {"extra": "foo"}, {"bundle_sha256": "0"*64}):
                sign(spec | update)
                with self.assertRaises(ValueError):
                    load_approved(policy, approval, "chat", keys)
            sign(spec)
            with self.assertRaises(ValueError):
                load_approved(policy, approval, "chat")
            load_approved(policy, approval, "chat", keys)
            source.write_bytes(b"b" * 90)
            with self.assertRaises(ValueError):
                load_approved(policy, approval, "chat", keys)

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "signed approval extra required")
    def test_signed_review_exact_file_and_pinned_reviewer(self):
        from hashlib import sha256
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from streamredact_adapter.approval import bundle_digest
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            policy, review, keys = root / "rules", root / "review", root / "reviewers"
            policy.write_bytes(b'{"dlp_patterns":["abc"]}')
            routes = ["chat", "responses", "anthropic"]
            spec = dict(owner="ops", reviewer="risk", revision="r1", routes=routes, expires="2099-01-01",
                        bundle_sha256=bundle_digest(sha256(policy.read_bytes()).hexdigest(), []))
            raw = json.dumps(spec).encode()
            review.write_bytes(raw)
            signer = Ed25519PrivateKey.generate()
            keys.write_text(json.dumps({"risk": signer.public_key().public_bytes_raw().hex()}))
            with self.assertRaises(ValueError):
                load_approved(policy, review, "chat", keys)
            sig = root / "review.sig"
            sig.write_bytes(signer.sign(raw))
            for route in routes:
                load_approved(policy, review, route, keys)
            review.write_bytes(raw + b" ")
            with self.assertRaises(ValueError):
                load_approved(policy, review, "chat", keys)
            review.write_bytes(raw)
            sig.write_bytes(Ed25519PrivateKey.generate().sign(raw))
            with self.assertRaises(ValueError):
                load_approved(policy, review, "chat", keys)

    async def test_expired_rejects_before_read_and_omits_payload(self):
        async def forbidden(*args):
            self.fail("expired policy reached the application")

        async def send(event):
            pass

        async def denied(scope, receive, send):
            await send({"type": "http.response.start", "status": 400, "headers": [(b"x", b"private")]})

        spec = dict(owner="ops", reviewer="risk", revision="r1", bundle_sha256="a"*64, expires="2027-01-01")
        for day, app, expected in [(date(2026, 12, 31), denied, 400), (date(2027, 1, 1), forbidden, 503)]:
            output = io.StringIO()
            with patch("streamredact_adapter.approval.today", return_value=day), redirect_stderr(output):
                await audit_app(app, spec, "chat")({"type": "http"}, forbidden, send)
            self.assertEqual(json.loads(output.getvalue())["status"], expected)
            self.assertNotIn("private", output.getvalue())


if __name__ == "__main__":
    unittest.main()
