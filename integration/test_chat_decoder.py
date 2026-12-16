"""Compare the native Chat stream with Python's JSON decoder and parsed policy."""
import json
import random
import unittest

from streamredact_adapter._chat_policy import inspect_messages
from streamredact_native import Scanner


def verdict(scanner, wire, step):
    scan = scanner.chat_stream()
    for start in range(0, len(wire), step):
        scan.push(wire[start:start + step])
    return scan.finish()


def parsed_verdict(scanner, wire):
    try:
        data = json.loads(wire)
        return "match" if inspect_messages(data, scanner) else "allow"
    except (ValueError, TypeError, AttributeError):
        return "unsupported"


class ChatDecoderTests(unittest.TestCase):
    def test_generated_envelopes_against_parsed_pre_call(self):
        rng = random.Random(9341)
        scanner = Scanner([r"\bDEMO-[0-9]{6}\b", r"\xF0\x9F\x8C\xB1"], [("account", "transfer", 3)])
        fragments = ["clean", "계좌", "🌱", "\t", "\\", '"', "\x00", "\r\n", "account", "transfer",
                     "account / transfer", "DEMO-123456!", "DEMO-123456x"]
        for case in range(128):
            fields = []
            for _ in range(rng.randrange(1, 5)):
                text = "".join(rng.choices(fragments, k=rng.randrange(6)))
                items = [("content", text), ("role", rng.choice(["user", "assistant"]))]
                rng.shuffle(items)
                fields.append(dict(items))
            items = [("messages", fields), ("model", "DEMO-123456"), ("stream", case % 3 == 0),
                     ("temperature", rng.choice([0, 0.123, 1e-9])), ("seed", case)]
            rng.shuffle(items)
            wire = json.dumps(dict(items), ensure_ascii=case % 2 == 0).encode()
            wire = wire.replace(b'"content"', b'"con\\u0074ent"') if case % 3 == 1 else wire
            expected = parsed_verdict(scanner, wire)
            for step in (1, rng.randrange(2, 65), len(wire)):
                with self.subTest(case=case, step=step):
                    self.assertEqual(verdict(scanner, wire, step), expected)

            # A damaged envelope may be valid with new content. Any definitive
            # native decision must still have the same meaning for the parsed hook.
            pos = rng.randrange(len(wire))
            changed = wire[:pos] + rng.choice([b"", b"\xff", b'"', b"0", b"\\"]) + wire[pos + 1:]
            native = verdict(scanner, changed, rng.randrange(1, 13))
            if native != "defer":
                with self.subTest(case=case, changed=changed):
                    self.assertEqual(native, parsed_verdict(scanner, changed))

    def test_empty_push_and_closed_session(self):
        scan = Scanner([], []).chat_stream()
        self.assertIsNone(scan.push(b""))
        scan.push(b'{"messages":[]}')
        self.assertEqual(scan.finish(), "allow")
        with self.assertRaises(RuntimeError):
            scan.push(b"")
        with self.assertRaises(RuntimeError):
            scan.finish()


if __name__ == "__main__":
    unittest.main()
