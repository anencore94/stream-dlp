"""A partial or inconsistent endurance log must never count as a release pass."""
import json
from pathlib import Path
import tempfile
import unittest

from check_soak import check, verify


class CheckTests(unittest.TestCase):
    def test_sample_limits(self):
        rows = [dict(seconds=t, count=t + 1, rss=1024) for t in range(0, 181, 60)]

        def read(samples):
            return check(samples, 180, "count", "rss", 1, lambda row: row["count"] % 2 == 1)

        self.assertEqual(read(rows), {"seconds": 180, "count": 181, "peak_sample_kib": 1024})
        for invalid in ([], [dict(rows[0], seconds=-0.5)] + rows[1:], rows[:-1], rows[:1] + rows[2:], rows + rows[-1:],
                        rows[:-1] + [dict(rows[-1], count=1)],
                        rows[:-1] + [dict(rows[-1], count=180)],
                        rows[:-1] + [dict(rows[-1], rss=1025)]):
            with self.subTest(samples=invalid), self.assertRaises(ValueError):
                read(invalid)


class ReleaseEvidenceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / "soak.csv").write_text(
            "seconds,fields,bytes,rss_kib\n" + "".join(
                f"{t},{12 * i},{12 * i * 16896},1024\n"
                for i, t in enumerate(range(0, 3601, 60), 1)))
        (self.folder / "slots.csv").write_text(
            "seconds,cycles,streams_closed,rss_kib\n" + "".join(
                f"{t},{i},{7 * i},1024\n" for i, t in enumerate(range(0, 1801, 60), 1)))
        self.rows = [
            dict(seconds=t, waves=t + 1, blocked=2 * t + 4, allowed=2 * t,
                 blocked_provider_bytes=0, allowed_body_bytes=100 * t, child_rss_kib=1024,
                 max_wave_ms=10.5, complete=False)
            for t in range(0, 1801, 60)
        ]
        self.rows.append(dict(self.rows[-1], seconds=1801, waves=1802, allowed=3604,
                              allowed_body_bytes=180200, complete=True))

    def read(self, rows):
        (self.folder / "gateway-soak.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows))
        return verify(self.folder)

    def test_balanced_controls_and_denials(self):
        self.assertEqual(self.read(self.rows)["proxy"]["waves"], 1802)

    def test_reject_inconsistent_gateway_evidence(self):
        for index, change in [
            (0, dict(allowed_body_bytes=1)), (1, dict(allowed_body_bytes=0)),
            (1, dict(allowed_body_bytes=1)), (2, dict(allowed_body_bytes=1)), (-1, dict(allowed_body_bytes=180000)),
            (2, dict(blocked_provider_bytes=1)), (2, dict(blocked_provider_bytes=False)),
            (2, dict(allowed=240.0)), (2, dict(complete=True)), (-1, dict(complete="false")),
            (2, dict(max_wave_ms=1)), (2, dict(max_wave_ms=float("nan"))),
        ]:
            rows = self.rows.copy()
            rows[index] = dict(rows[index], **change)
            with self.subTest(index=index, change=change), self.assertRaises(ValueError):
                self.read(rows)


if __name__ == "__main__":
    unittest.main()
