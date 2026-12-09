"""The benchmark must verify what the transport sees before reporting any timings."""
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import native_hooks as bench


class NativeCostsTests(unittest.IsolatedAsyncioTestCase):
    async def test_clean_and_rewritten_requests_reach_the_transport_once(self):
        for marker in ("ordinary text", "PRIVATE_LABEL"):
            raw = bench.payload(4096, marker)
            masked = raw.replace(b"PRIVATE_LABEL", b"[removed]")
            self.assertEqual(len(raw), 4096)
            for name, path in bench.paths().items():
                with self.subTest(marker=marker, path=name):
                    await path.run(raw, 200, raw if name == "baseline" else masked)
                    self.assertEqual(path.calls, 1)
                    self.assertEqual(path.body, raw if name == "baseline" else masked)

    async def test_transform_and_veto_reject_before_first_byte(self):
        for name, path in bench.paths().items():
            with self.subTest(path=name):
                checks = await bench.denials(path, name, 4096)
                self.assertEqual(checks["calls"], 0)
                self.assertEqual(checks["bytes"], 0)
                self.assertEqual(checks["statuses"], [400] if name == "baseline" else [400, 400, 403])

    async def test_report_separates_private_callbacks_from_gateway_time(self):
        result = await bench.measure(4096, 3, random.Random(bench.SEED))
        for workload in ("clean", "mask"):
            row = result[workload]
            self.assertEqual(set(row["admission"]), {"baseline", "python", "native"})
            self.assertEqual(set(row["custom_pair_p50_us"]), {"python", "native"})
            for stats in row["admission"].values():
                self.assertGreaterEqual(stats["p95_us"], stats["p50_us"])
                self.assertGreater(stats["exchanges_s"], 0)

    async def test_guard_against_broken_positive_and_negative_controls(self):
        path = bench.paths()["baseline"]
        raw = bench.payload(4096, "ordinary text")
        with self.assertRaises(RuntimeError):
            await path.run(raw, 200, b"wrong")
        with self.assertRaises(RuntimeError):
            await path.run(raw, 400, None)


if __name__ == "__main__":
    unittest.main()
