"""Verify exported pixels and samples using local OCR and speech recognition."""
from base64 import b64encode
import io
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
import wave

from PIL import Image, ImageChops
import tesserocr as tess
from streamredact import Scanner

ROOT = Path(__file__).resolve().parents[2] / "examples/media"
DATA = Path(os.environ["MEDIA_TESSDATA"]).resolve()
api = runpy.run_path(str(ROOT / "redact.py"))
ID = Scanner([r"DEMO-[0-9]{6}\b"])
THREE = Scanner([r"\bthree\b"])


def read_pcm(path):
    with wave.open(path, "rb") as wav:
        return wav.getparams(), wav.readframes(wav.getnframes())


class FileExports(unittest.TestCase):
    def test_portable_demo(self):
        with tempfile.TemporaryDirectory() as d:
            output = Path(d) / "media.html"
            subprocess.run([sys.executable, "-I", str(ROOT / "offline.py"), str(output)], check=True)
            page = output.read_text(encoding="utf-8")
            for name in ("ticket.png", "masked.png", "digits.wav", "muted.wav"):
                self.assertIn(f'download="{name}"', page)
                self.assertEqual(page.count(b64encode((ROOT / name).read_bytes()).decode()), 2)

    def test_ticket_pixels(self):
        data, boxes = api["mask_png"](ROOT / "ticket.png", ID, DATA)
        self.assertEqual(len(boxes), 1)
        with Image.open(ROOT / "ticket.png") as before, Image.open(io.BytesIO(data)) as after:
            self.assertEqual(after.size, before.size)
            self.assertEqual(after.info, {})
            with Image.open(ROOT / "masked.png") as sample:
                self.assertIsNone(ImageChops.difference(sample, after).getbbox())
            self.assertEqual(after.crop((438, 258, 687, 285)).getextrema(), ((0, 0),) * 3)
            region = (425, 245, 700, 300)
            before.paste(after.crop(region), region)
            self.assertIsNone(ImageChops.difference(before, after).getbbox())
            with tess.PyTessBaseAPI(path=str(DATA), lang="eng", psm=tess.PSM.SPARSE_TEXT) as reader:
                reader.SetImage(after)
                words = reader.GetUTF8Text().split()
                self.assertNotIn("DEMO-123456", words)
                self.assertIn("DEMO-1234567", words)

    def test_voice_samples(self):
        source = ROOT / "digits.wav"
        params, before = read_pcm(str(source))
        data, spans = api["mute_wav"](source, THREE, digits=True)
        result, after = read_pcm(io.BytesIO(data))
        self.assertEqual(result, params)
        self.assertEqual(len(spans), 1)
        lo, hi = spans[0]
        # Known placement of the separately synthesized third word.
        self.assertTrue(24432 <= lo <= 28932 < 35705 <= hi <= 40205)
        self.assertTrue(any(before[2 * 28932:2 * 35705]))
        self.assertEqual(after[2 * lo:2 * hi], bytes(2 * (hi - lo)))
        self.assertEqual(before[:2 * lo], after[:2 * lo])
        self.assertEqual(before[2 * hi:], after[2 * hi:])
        self.assertEqual([w for w, _ in api["recognize"](before, True)],
                         "one two three four five".split())
        # A longer pause can change decoding of adjacent, untouched words.
        recognized = [w for w, _ in api["recognize"](after, True)]
        self.assertNotIn("three", recognized)
        self.assertIn("one", recognized)
        self.assertIn("five", recognized)
        self.assertEqual(data, (ROOT / "muted.wav").read_bytes())

    def test_two_matches(self):
        _, spans = api["mute_wav"](ROOT / "digits.wav", Scanner(["one", "five"]), digits=True)
        self.assertEqual(len(spans), 2)

    def test_no_hit_or_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out.wav"
            cmd = [sys.executable, "-I", str(ROOT / "redact.py"), str(ROOT / "digits.wav"),
                   str(out), "--digits", "--pattern"]
            self.assertNotEqual(subprocess.run(cmd + ["nine"], capture_output=True).returncode, 0)
            self.assertFalse(out.exists())
            subprocess.run(cmd + ["three"], check=True, capture_output=True)
            first = out.read_bytes()
            self.assertNotEqual(subprocess.run(cmd + ["four"], capture_output=True).returncode, 0)
            self.assertEqual(out.read_bytes(), first)

    def test_invalid_inputs(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bad.wav"
            path.write_bytes((ROOT / "digits.wav").read_bytes()[:-16])
            with self.assertRaisesRegex(ValueError, "truncated"):
                api["mute_wav"](path, THREE, digits=True)
            png = Path(d) / "alpha.png"
            Image.new("RGBA", (64, 64)).save(png)
            with self.assertRaisesRegex(ValueError, "opaque"):
                api["mask_png"](png, ID, DATA)


if __name__ == "__main__":
    unittest.main()
