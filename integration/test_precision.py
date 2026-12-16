"""Opt-in controls for tool results and honest, ordered multi-turn transcripts."""
import json
import tempfile
import unittest
from pathlib import Path

from streamredact_adapter.rules import load_agent_policy
from streamredact_adapter.sessions import SessionGuard, SignalPolicy
from streamredact_native import RenameIndex, Scanner

CARD = r"\b4[0-9]{3}(?:[ -]?[0-9]{4}){3}\b"
SOURCE = b"def estimate_quota(units): return units * 137 + 1234567"
RENAMED = b"def cost(n):\n return n*137+1234567"
SIGNALS = {"patterns": ["postal=", "birth=", "role="], "groups": [[0, 1]], "window": 3}


class PrecisionTests(unittest.TestCase):
    def load(self, **params):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "rules.json"
            ref = path.with_suffix(".py")
            ref.write_bytes(SOURCE)
            if params.get("dlp_code_files") is True:
                params["dlp_code_files"] = [str(ref)]
            path.write_text(json.dumps(params))
            return load_agent_policy(path)

    def test_card_controls_and_decoded_chat(self):
        checked = Scanner([CARD], [], luhn=[0])
        bad = b"4111111111111119"
        good = b"4242-4242-4242-4242"
        self.assertIsNotNone(Scanner([CARD], []).scan_chunks([bad]))
        self.assertIsNone(checked.scan_chunks([bad]))
        payload = bad + b" " + good
        for i in range(len(payload)+1):
            scan = checked.scan()
            scan.push(payload[:i])
            scan.push(payload[i:])
            self.assertEqual(scan.finish(), (0, 17, len(payload)))
        for text, expected in ((bad, "allow"), (good, "match")):
            chat = checked.chat_stream()
            envelope = json.dumps({"messages": [{"role": "user", "content": text.decode()}]}).encode()
            for b in envelope.replace(b"4", b"\\u0034"):
                chat.push(bytes([b]))
            self.assertEqual(chat.finish(), expected)

    def test_consistent_renames_and_snapshot_policy(self):
        index = RenameIndex([SOURCE], tokens=12)
        scan = index.scan()
        for b in RENAMED:
            scan.push(bytes([b]))
        self.assertEqual(scan.finish(), (0, 0, len(RENAMED)))
        self.assertEqual(index.scan_chunks([RENAMED]), (0, 0, len(RENAMED)))
        opts = dict(dlp_code_files=True, dlp_code_width=48)
        self.assertFalse(self.load(**opts).inspect_tool_result(RENAMED.decode()))
        policy = self.load(**opts, dlp_rename_tokens=12)
        self.assertTrue(policy.inspect_tool_result(RENAMED.decode()))
        self.assertTrue(policy.inspect_tool_call("write", json.dumps({"text": RENAMED.decode()})))
        self.assertFalse(policy.inspect_tool_result("def cost(n): return m * 137 + 1234567"))
        self.assertFalse(policy.inspect_tool_result("def cost(n): return n * 137 + 1234568"))

    def test_accepted_window_groups_refresh_denial_and_retries(self):
        guard = SessionGuard(Scanner(["blocked"], []), signal_policy=SignalPolicy(**SIGNALS))
        for i, (text, deny) in enumerate([
            (b"postal=A", False), (b"role=QA", False), (b"postal=B", False),
            (b"public", False), (b"birth=2000", True), (b"blocked", True),
            (b"birth=2000", True), (b"other", False), (b"birth=2000", False),
        ]):
            for _ in range(2):
                self.assertEqual(guard.inspect("a", "same", i, text), deny)
        self.assertFalse(guard.inspect("b", "same", 0, b"postal=A"))
        self.assertFalse(guard.inspect("a", "other", 0, b"postal=A"))
        guard.close("a", "same")
        self.assertFalse(guard.inspect("a", "same", 0, b"postal=A"))
        self.assertTrue(guard.inspect("a", "same", 1, b"birth=2000"))
        # A denial cannot add its other signals to subsequent turns.
        self.assertFalse(guard.inspect("a", "same", 2, b"postal=B"))

    def test_chat_replay_excludes_assistant_and_expires_old_signals(self):
        policy = self.load(dlp_cross_turn=True, dlp_signals=SIGNALS)

        def inspect(*values):
            return policy.inspect({"messages": [{"role": "user", "content": v} for v in values]})

        self.assertTrue(inspect("postal=A", "public", "birth=2000"))
        self.assertTrue(inspect("postal=A birth=2000"))
        self.assertFalse(inspect("postal=A", "public", "next", "birth=2000"))
        self.assertFalse(inspect("role=QA", "birth=2000"))
        self.assertFalse(policy.inspect({"messages": [
            {"role": "assistant", "content": "postal=A"}, {"role": "user", "content": "birth=2000"}]}))
        self.assertFalse(inspect("birth=2000"))
        self.assertFalse(inspect("postal=A"))

    def test_scoped_signals_agree_with_full_accepted_history(self):
        import itertools

        policy = SignalPolicy(["one", "two", "three"], groups=[[0, 1], [1, 2]], window=3)
        guard = SessionGuard(Scanner(["veto"], []), capacity=1024, signal_policy=policy)
        fields = (b"one", b"two", b"three", b"public", b"veto two")
        for key, sequence in enumerate(itertools.product(fields, repeat=4)):
            history = []
            for turn, field in enumerate(sequence):
                window = history[-2:] + [field]
                denied = field.startswith(b"veto") or (b"two" in window and
                                                        (b"one" in window or b"three" in window))
                self.assertEqual(guard.inspect("example", str(key), turn, field), denied)
                if not denied:
                    history.append(field)

    def test_invalid_config_is_rejected(self):
        for bad in ([0, 0], [True], [1], [-1], None):
            with self.assertRaises(ValueError):
                self.load(dlp_patterns=[CARD], dlp_luhn=bad)
        for change in ({"window": False}, {"window": 0}, {"groups": []}, {"groups": [[3]]},
                       {"groups": [[0, 0]]}, {"groups": [[True]]}, {"threshold": 1}, {"typo": True}):
            with self.assertRaises(ValueError):
                self.load(dlp_cross_turn=True, dlp_signals={**SIGNALS, **change})
        for args in ({"dlp_signals": SIGNALS}, {"dlp_rename_tokens": 12},
                     {"dlp_code_files": True, "dlp_code_width": 48, "dlp_rename_tokens": 11}):
            with self.assertRaises(ValueError):
                self.load(**args)


if __name__ == "__main__":
    unittest.main()
