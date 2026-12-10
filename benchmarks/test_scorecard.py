"""Maintainers must be able to verify the published tables without running a proxy."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scorecard


class ScorecardTests(unittest.TestCase):
    def test_reference_tables_match(self):
        self.assertEqual(scorecard.render(), scorecard.CARD.read_text(encoding="utf-8"))

    def test_sdk_evidence(self):
        self.assertEqual(scorecard.render(scorecard.SDK_CARD), scorecard.SDK_CARD.read_text(encoding="utf-8"))
        lines = (scorecard.DATA / "go-sdk/bifrost-native.txt").read_text().splitlines()
        with self.assertRaises(ValueError):
            scorecard.sdk_samples([line for line in lines if "/direct-" not in line])
        report = json.loads((scorecard.DATA / "go-sdk/load.json").read_bytes())
        report["measurements"][1] = report["measurements"][0]
        with self.assertRaises(ValueError):
            scorecard.sdk_load(report)

    def test_go_json_evidence(self):
        card = scorecard.JSON_CARD
        self.assertEqual(scorecard.render(card), card.read_text(encoding="utf-8"))
        samples = (scorecard.DATA / "go-json/native-after.txt").read_text().splitlines()
        row = next(s for s in samples if s.startswith("BenchmarkInspect/"))
        for lines in ([s for s in samples if s != row], samples + [row]):
            with self.assertRaises(ValueError):
                scorecard.go_inspect_samples(lines)
        report = json.loads((scorecard.DATA / "go-json/load.json").read_bytes())
        report["measurements"][-1] = report["measurements"][0]
        with self.assertRaises(ValueError):
            scorecard.go_json_load(report)

    def test_sidecar_rejects_leaks_and_incomplete_samples(self):
        report = json.loads((scorecard.DATA / "gateway.json").read_bytes())
        case = report["cases"][0]
        case["denied_mock_bytes"] = 1
        with self.assertRaises(ValueError):
            scorecard.gateway(report)
        case["denied_mock_bytes"] = 0
        case["waves"]["guarded"].pop()
        with self.assertRaises(ValueError):
            scorecard.gateway(report)

    def test_missing_or_duplicate_measurement(self):
        rows = scorecard.hook_rows()
        first = next(row for row in rows if row["kind"] == "sample")
        for invalid in ([row for row in rows if row is not first], [*rows, first]):
            with self.assertRaises(ValueError):
                scorecard.hooks(invalid)

    def test_no_mixing_different_spool_runs_or_incomplete_delivery(self):
        latency = json.loads((scorecard.DATA / "spool-latency.json").read_bytes())
        memory = json.loads((scorecard.DATA / "spool-memory.json").read_bytes())
        with self.assertRaises(ValueError):
            scorecard.uploads(latency, {**memory, "middleware_sha256": "different"})
        latency["runs"][0]["waves"][0]["provider_body_bytes"] -= 1
        with self.assertRaises(ValueError):
            scorecard.uploads(latency, memory)


if __name__ == "__main__":
    unittest.main()
