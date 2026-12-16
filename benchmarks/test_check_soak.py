"""A partial or inconsistent endurance log must never count as a release pass."""
import unittest

from check_soak import check


class CheckTests(unittest.TestCase):
    def test_sample_limits(self):
        rows = [dict(seconds=t, count=t + 1, rss=1024) for t in range(0, 181, 60)]

        def read(samples):
            return check(samples, 180, "count", "rss", 1, lambda row: row["count"] % 2 == 1)

        self.assertEqual(read(rows), {"seconds": 180, "count": 181, "peak_sample_kib": 1024})
        for invalid in ([], rows[:-1], rows[:1] + rows[2:], rows + rows[-1:],
                        rows[:-1] + [dict(rows[-1], count=1)],
                        rows[:-1] + [dict(rows[-1], count=180)],
                        rows[:-1] + [dict(rows[-1], rss=1025)]):
            with self.subTest(samples=invalid), self.assertRaises(ValueError):
                read(invalid)


if __name__ == "__main__":
    unittest.main()
