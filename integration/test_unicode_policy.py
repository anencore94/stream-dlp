"""A local agent sends escaped text parts, with policy comparison enabled only when selected."""
import json
import tempfile
import unittest
import unicodedata
from pathlib import Path

from streamredact_adapter.agent import AgentPolicy
from streamredact_adapter.rules import load_agent_policy
from streamredact_native import Scanner, normalize_for_match


class ComparisonTests(unittest.TestCase):
    def test_finance_reference_and_non_ascii_inputs(self):
        for text in ("지금 송\u200b금해", "모의계좌：０００－１２３-４５６７", "순수 한글", "e\u0301", "Ａ\tß-x",
                     "𝔥𝔢𝔩𝔩𝔬", "a\x1cb", "😀", "", unicodedata.normalize("NFD", "모의계좌")):
            filtered = text.translate(str.maketrans("", "", "\u200b\u200c\u200d\ufeff"))
            expected = "".join(c for c in unicodedata.normalize("NFKC", filtered)
                               if not c.isspace() and c != "-")
            self.assertEqual(normalize_for_match(text), expected)

    def test_opt_in_retains_original_rules_and_text(self):
        policy = {"dlp_patterns": ["지금송금해", "A-B"]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.json"

            def load(**options):
                path.write_text(json.dumps({**policy, **options}))
                return load_agent_policy(path)

            hidden = "지금 송\u200b금해"
            self.assertFalse(load().inspect_tool_result(hidden))
            guard = load(dlp_normalize=True)
            self.assertTrue(guard.inspect_tool_result(hidden))
            self.assertTrue(guard.inspect_tool_result("A-B"))
            self.assertFalse(guard.inspect_tool_result("송금 안내"))
            with self.assertRaises(ValueError):
                load(dlp_normalize=1)

    def test_user_text_parts_checked_separately_and_together(self):
        policy = AgentPolicy(Scanner([r"\bDEMO-[0-9]{6}\b", "지금송금해"], []), normalize=True)

        def check(parts):
            values = [{"type": "text", "text": v} if isinstance(v, str) else v for v in parts]
            return policy.inspect({"messages": [{"role": "user", "content": values}]})

        self.assertFalse(check(["Read", " the public file."]))
        self.assertTrue(check(["DEMO-123", "456"]))
        self.assertTrue(check(["DEMO-123456", "x"]))
        self.assertTrue(check(["지금 송", "\u200b금해"]))
        for invalid in ([], [{"type": "image_url"}], [{"type": "text", "text": 3}],
                        [{"type": "text", "text": "ok", "extra": "x"}]):
            with self.assertRaises(ValueError):
                check(invalid)


if __name__ == "__main__":
    unittest.main()
