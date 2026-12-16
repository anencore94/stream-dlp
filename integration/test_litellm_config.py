"""Gateway startup from a named policy in a trusted, local LiteLLM YAML file."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from streamredact_adapter.agent import AgentPolicy
from streamredact_adapter.litellm import StreamRedact, load_litellm_scanner


class SharedConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "litellm.yaml"
        self.params = {
            "guardrail": "streamredact_adapter.litellm.StreamRedact", "mode": "pre_call", "default_on": True,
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
        hook = StreamRedact(guardrail_name="outbound", dlp_patterns=self.params["dlp_patterns"],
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

    def test_local_references_are_snapshotted_at_startup_for_both_guards(self):
        reference = self.path.with_name("protected.py")
        reference.write_bytes(b"def quote(units):\n    return units * 135 + fixed_base_rate")
        options = {"dlp_agent_mode": True, "dlp_code_files": [str(reference)], "dlp_code_width": 40,
                   "dlp_patterns": [], "dlp_proximity": []}
        self.params.update(options)
        policy = self.load()
        self.assertIsInstance(policy, AgentPolicy)
        hook = StreamRedact(guardrail_name="outbound", **options)
        reference.unlink()
        for content, hit in (("def quote(units): return units*135+fixed_base_rate", True),
                             ("def quote(units): return units*235+fixed_base_rate", False)):
            data = {"messages": [{"role": "user", "content": content}]}
            self.assertEqual(policy.inspect(data), hit)
            self.assertEqual(hook.inspect(data), hit)
        with self.assertRaises(ValueError):
            self.load()

    def test_bad_agent_settings_never_silently_disable_inspection(self):
        for options in ({"dlp_agent_mode": "false"}, {"dlp_code_files": ["relative.py"]},
                        {"dlp_agent_mode": True, "dlp_code_files": []},
                        {"dlp_agent_mode": True, "dlp_code_width": 64},
                        {"dlp_agent_mode": True, "dlp_code_files": ["relative.py"]},
                        {"dlp_agent_mode": True, "dlp_code_files": [str(self.path)], "dlp_code_width": True},
                        {"dlp_agent_mdoe": True}):
            with self.subTest(options=options):
                self.entry["litellm_params"] = {**self.params, **options}
                with self.assertRaises(ValueError):
                    self.load()
                with self.assertRaises(ValueError):
                    StreamRedact(guardrail_name="outbound", **options)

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
