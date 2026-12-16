"""An agent reads a file in pieces before deciding whether to release its contents."""

import unittest

from streamredact_native import CodeIndex


class CodeIndexTests(unittest.TestCase):
    def test_raw_offsets_across_indentation_and_arbitrary_chunks(self):
        fragment = b"return unit_price * items_count - member_discount"
        reformatted = b"return\n    unit_price*items_count -\t member_discount"
        width = len(fragment.replace(b" ", b""))
        index = CodeIndex([b"x" * width, b"def charge():\n    " + fragment], width=width)
        prefix = "결과\n".encode()
        text = prefix + reformatted + b"\n"
        expected = (1, len(prefix), len(prefix) + len(reformatted))
        self.assertGreater(index.index_bytes, 0)
        self.assertEqual(index.scan_chunks([text]), expected)
        for split in range(len(text) + 1):
            session = index.scan()
            session.push(text[:split])
            self.assertEqual(session.push(text[split:]), expected)
            self.assertEqual(session.finish(), expected)
        self.assertIsNone(index.scan_chunks([text.replace(b"unit_price", b"list_price")]))

    def test_lifetime_and_field_isolation(self):
        first = b"0123456789abcdef"
        second = b"fedcba9876543210"
        index = CodeIndex([first + second], width=32)
        left, right = index.scan(), index.scan()
        del index
        self.assertIsNone(left.push(first))
        self.assertIsNone(right.push(second))
        self.assertIsNone(right.finish())
        self.assertEqual(left.push(second), (0, 0, 32))
        self.assertEqual(left.finish(), (0, 0, 32))
        with self.assertRaises(RuntimeError):
            left.push(b"")
        with self.assertRaises(RuntimeError):
            left.finish()

    def test_policy_rejection(self):
        for sources, width in (([], 64), ([b"x" * 64], 31), ([b"x" * 2048], 1025),
                               ([b" " * 64], 64), ([b"x" * (1024 * 1024 + 1)], 64)):
            with self.assertRaises(ValueError):
                CodeIndex(sources, width=width)


if __name__ == "__main__":
    unittest.main()
