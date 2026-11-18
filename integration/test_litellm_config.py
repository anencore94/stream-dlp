"""Gateway startup from a named policy in a trusted, local LiteLLM YAML file."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from stream_dlp_adapter.litellm import StreamDlp, load_litellm_scanner
import yaml


class SharedConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "litellm.yaml"
        self.params = {
            "guardrail": "stream_dlp_adapter.litellm.StreamDlp", "mode": "pre_call", "default_on": True,
            "dlp_patterns": [r"\bCASE-[0-9]{3}\b"], "dlp_proximity": [["first", "last", 3]],
        }
        self.entry = {"guardrail_name": "outbound", "litellm_params": self.params}
        self.config = {"guardrails": [self.entry]}

    def load(self):
        self.path.write_text(yaml.safe_dump(self.config), encoding="utf-8")
        return load_litellm_scanner(self.path, guardrail_name="outbound")

    def test_shared_nondefault_rules(self):
        self.config["guardrails"].insert(0, {"guardrail_name": "another-hook"})
        self.params["mode"] = ["pre_call", "post_call"]
        scanner = self.load()
        hook = StreamDlp(guardrail_name="outbound", dlp_patterns=self.params["dlp_patterns"],
                         dlp_proximity=self.params["dlp_proximity"])
        for content, expected_hit in (("case-123!", (0, 0, 8)), ("last / first", (1, 0, 12)),
                                      ("CASE-123x", None), ("DEMO-123456", None)):
            self.assertEqual(scanner.scan_chunks([content.encode()]), expected_hit)
            self.assertEqual(hook.inspect({"messages": [{"content": content}]}), expected_hit is not None)

    def test_defaults_and_explicit_empty_rule_families(self):
        del self.params["dlp_patterns"]
        self.params["dlp_proximity"] = []
        scanner = self.load()
        self.assertIsNotNone(scanner.scan_chunks([b"DEMO-123456"]))
        self.assertIsNone(scanner.scan_chunks([b"account to transfer"]))
        self.params["dlp_patterns"] = []
        with self.assertRaises(ValueError):
            self.load()

    def test_inconsistent_deployments_fail_at_startup(self):
        for changes in ({"guardrail": "other.Callback"}, {"mode": "during_call"}, {"default_on": False},
                        {"dlp_paterns": []}, {"dlp_patterns": "os.environ/POLICY"},
                        {"dlp_patterns": ["os.environ/RULE"]}, {"dlp_proximity": [["a", "b", True]]}):
            with self.subTest(changes=changes):
                self.entry["litellm_params"] = {**self.params, **changes}
                with self.assertRaises(ValueError):
                    self.load()
        self.entry["litellm_params"] = self.params
        for entries in ([], [self.entry, self.entry]):
            self.config["guardrails"] = entries
            with self.assertRaisesRegex(ValueError, "exactly one"):
                self.load()
        self.config = {"include": ["more.yaml"], "guardrails": [self.entry]}
        with self.assertRaisesRegex(ValueError, "resolved YAML"):
            self.load()


if __name__ == "__main__":
    unittest.main()
