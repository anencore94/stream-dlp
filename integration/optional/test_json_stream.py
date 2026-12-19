"""Check the installed Rust JSON adapter against blocking binary I/O."""
import io
import unittest

from streamredact import Scanner

PATHS = ["$.messages[*].content", "$.messages[*].name"]
DATA = br'{"messages":[{"content":"DEMO\u002D123456","name":"DEMO-234567","role":"user"},{"role":"assistant","content":"DEMO-123456"}]}'
POLICY = Scanner([r"DEMO-[0-9]{6}\b"])


class Tiny(io.BytesIO):
    def read(self, size=-1):
        return super().read(1)

    def write(self, chunk):
        return super().write(chunk[:3])


class JsonStream(unittest.TestCase):
    def test_files(self):
        out = Tiny()
        stats = POLICY.redact_json(Tiny(DATA), out, PATHS, replacement='"', when=("role", "user", 128))
        self.assertEqual(stats, (2, 2))
        self.assertEqual(out.getvalue(), br'{"messages":[{"content":"\"","name":"\"","role":"user"},{"role":"assistant","content":"DEMO-123456"}]}')
        out = Tiny()
        self.assertEqual(POLICY.redact_json(Tiny(DATA), out, PATHS), (3, 3))
        self.assertNotIn(b"DEMO", out.getvalue())

    def test_bad_input(self):
        for data in (DATA[:-1], DATA.replace(b'"role"', b'"r"'), DATA.replace(b'"user"', b'null')):
            with self.assertRaises(OSError):
                POLICY.redact_json(Tiny(data), Tiny(), PATHS, when=("role", "user", 128))
        with self.assertRaises(OSError):
            POLICY.redact_json(Tiny(DATA), Tiny(), PATHS, when=("role", "user", 20))
        with self.assertRaises(ValueError):
            POLICY.redact_json(Tiny(DATA), Tiny(), PATHS * 2)

    def test_io_failure(self):
        calls = []

        class Broken:
            def write(self, data):
                calls.append(len(data))
                raise RuntimeError("sink failed")

        with self.assertRaisesRegex(RuntimeError, "sink failed"):
            POLICY.redact_json(Tiny(DATA), Broken(), PATHS)
        self.assertEqual(len(calls), 1)
        with self.assertRaises(OSError):
            POLICY.redact_json(io.StringIO('""'), Tiny(), ["$"])

    def test_early_write(self):
        source = io.BytesIO(b'"' + b'x' * 65536 + b'DEMO-123456"')
        reads = []

        class Observed(io.BytesIO):
            def write(self, data):
                reads.append(source.tell())
                return super().write(data)

        output = Observed()
        self.assertEqual(POLICY.redact_json(source, output, ["$"]), (1, 1))
        self.assertLess(reads[0], len(source.getvalue()))
        self.assertEqual(output.getvalue(), b'"' + b'x' * 65536 + b'"')


if __name__ == "__main__":
    unittest.main()
