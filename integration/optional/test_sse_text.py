"""Exercise the public wheel with a real SSE parser and synthetic transport."""
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "examples/streaming/sse_text.py"
demo = runpy.run_path(str(SCRIPT))
replay, response = demo["replay"], demo["response"]


class TextEvents(unittest.TestCase):
    def test_standalone_output_matches_guide(self):
        guide = (ROOT / "docs/stream-redaction.md").read_text(encoding="utf-8")
        section = guide.split("## Try a split ID with httpx-sse", 1)[1].split("\n## ", 1)[0]
        expected = section.split("```text\n", 1)[1].split("```", 1)[0]
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "sse_text.py").write_bytes(SCRIPT.read_bytes())
            result = subprocess.run([sys.executable, "-I", "sse_text.py"], cwd=folder,
                                    capture_output=True, check=True, timeout=15)
        self.assertEqual(result.stdout, expected.encode())
        self.assertEqual(result.stderr, b"")

    def test_every_event_split(self):
        for text, expected in [("한🙂 DEMO-123456", "한🙂 [ID]"),
                               ("한🙂 DEMO-1234567", "한🙂 DEMO-1234567")]:
            for cut in range(len(text) + 1):
                self.assertEqual(b"".join(replay(response([text[:cut], "", text[cut:]]))),
                                 expected.encode())

    def test_every_wire_split_including_utf8_and_crlf(self):
        wire = response(["한🙂 DEMO-12", "3456 closed"]).replace(b"\n", b"\r\n")
        for cut in range(1, len(wire)):
            with self.subTest(cut=cut):
                parts = iter([wire[:cut], wire[cut:]])
                self.assertEqual(b"".join(replay(parts)), "한🙂 [ID] closed".encode())

    def test_http_error_is_not_displayed(self):
        failure = httpx.Response(503, headers={"Content-Type": "text/event-stream"},
                                 content=response(["private error details"]))
        with patch.object(httpx.MockTransport, "handle_request", return_value=failure):
            with self.assertRaises(httpx.HTTPStatusError):
                list(replay(b""))

    def test_decode_before_filter_and_reset_between_responses(self):
        raw = response(["DEMO-12", "3456"]).replace(b"3456", b"\\u0033456")
        self.assertEqual(b"".join(replay(raw)), b"[ID]")
        for text in ["DEMO-12", "3456"]:
            self.assertEqual(b"".join(replay(response([text]))), text.encode())

    def test_malformed_or_interrupted(self):
        for wire, error in [(b'data: {"text":12}\n\n', ValueError),
                            (b'data: {"text":"DEMO-12"}\n\n', EOFError)]:
            with self.assertRaises(error):
                list(replay(wire))

    def test_output_before_completion(self):
        class Event:
            data = "test"

            def json(self):
                return {"text": "x" * 65536}

        def source():
            yield Event()
            self.fail("read past the first event before emitting any bytes")

        self.assertTrue(next(demo["filtered"](source())))


if __name__ == "__main__":
    unittest.main()
