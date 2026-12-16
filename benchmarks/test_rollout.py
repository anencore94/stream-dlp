import unittest
from rollout import verify


class Counters(unittest.TestCase):
    def test_block_requires_zero_change_even_for_connection_only(self):
        before = (1, 12, 1)
        self.assertEqual(verify(before, before, True, 4), [0, 0, 0])
        for after in [(2, 12, 1), (1, 13, 1), (1, 12, 2)]:
            with self.assertRaises(RuntimeError):
                verify(before, after, True, 4)

    def test_allow_requires_all_deliveries_and_nonempty_input(self):
        self.assertEqual(verify((0, 0, 0), (1, 50, 4), False, 4), [1, 50, 4])
        for after in [(1, 50, 3), (1, 0, 4)]:
            with self.assertRaises(RuntimeError):
                verify((0, 0, 0), after, False, 4)


if __name__ == "__main__":
    unittest.main()
