"""Exercise complete request masking independently of the CLI reporting cap."""
from pathlib import Path
import sys
import tempfile
import unittest

from streamredact_adapter.findings import MAX_FINDINGS, NamedRules

PATTERN = r"DEMO-[0-9]{6}\b"
VALUE = "DEMO-123456"
MARKER = "[REDACTED:pattern/0]"


class DenseMasking(unittest.TestCase):
    def test_reports_stay_bounded_while_masking_covers_the_field(self):
        rules = NamedRules({"dlp_patterns": [PATTERN]})
        for count in (MAX_FINDINGS - 1, MAX_FINDINGS, MAX_FINDINGS + 1):
            raw = (VALUE + " ") * count + VALUE + "7"
            self.assertEqual(len(list(rules.findings(raw.encode()))), min(MAX_FINDINGS, count))
            masked, names = rules.mask(raw)
            self.assertEqual(masked, (MARKER + " ") * count + VALUE + "7")
            self.assertEqual(names, ["pattern/0"] * count)

    def test_code_before_pattern_keeps_report_order(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.py"
            reference = "abcdefghijklmnopqrstuvwxyz012345"
            source.write_text(reference)
            rules = NamedRules({"dlp_patterns": [PATTERN], "dlp_code_files": [str(source)],
                                "dlp_code_width": 32})
            masked, names = rules.mask(reference + " " + VALUE)
            self.assertEqual(masked, "[REDACTED:code/source.py] " + MARKER)
            self.assertEqual(names, ["pattern/0", "code/source.py"])

    def test_mixed_rules_and_multibyte_markers_across_large_field(self):
        rules = NamedRules({"dlp_patterns": [PATTERN, "REF-[0-9]{4}"]})
        prefix = "메시지🙂 " * 6000
        count = MAX_FINDINGS // 2 + 1
        raw = VALUE + " " + prefix + (VALUE + " REF-1234 ") * count + "DEMO-1234567"
        masked, names = rules.mask(raw, template="〈{rule}〉")
        expected = "〈pattern/0〉 " + prefix + "〈pattern/0〉 〈pattern/1〉 " * count
        self.assertEqual(masked, expected + "DEMO-1234567")
        self.assertEqual(names, ["pattern/0"] + ["pattern/0", "pattern/1"] * count)
        self.assertEqual(rules.mask("safe 🙂"), ("safe 🙂", []))

    def test_code_only_and_overlapping_code_keep_original_priority(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.py"
            reference = "abcdefghijklmnopqrstuvwxyz012345"
            source.write_text(reference)
            settings = {"dlp_code_files": [str(source)], "dlp_code_width": 32}
            rules = NamedRules(settings)
            self.assertEqual(rules.mask(reference), ("[REDACTED:code/source.py]", ["code/source.py"]))
            rules = NamedRules({**settings, "dlp_patterns": [reference]})
            self.assertEqual(rules.mask(reference), (MARKER, ["pattern/0", "code/source.py"]))


class LiveMasking(unittest.TestCase):
    def test_provider_receives_complete_masks_and_no_bytes_for_code(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from test_litellm_unified import ROUTES, call, proxy

        with tempfile.TemporaryDirectory() as folder:
            reference = "def calculate_usage(units): return units*137+1234567"
            source = Path(folder) / "source.py"
            source.write_text(reference)
            settings = {"dlp_patterns": [PATTERN], "dlp_action": "mask",
                        "dlp_code_files": [str(source)], "dlp_code_width": 32}
            with proxy(settings) as (port, provider):
                path, body = ROUTES["chat"]
                count = MAX_FINDINGS + 1
                raw = (VALUE + " ") * count
                status, _ = call(port, path, body(raw + "done"))
                self.assertEqual(status, 200)
                sent = provider.bodies[-1][1]["messages"][-1]["content"]
                self.assertEqual(sent, (MARKER + " ") * count + "done")
                before = provider.snapshot()
                status, _ = call(port, path, body(raw + reference))
                self.assertEqual(status, 400)
                self.assertEqual(provider.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
