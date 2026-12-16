"""Check an operator's standalone unified configuration without contacting a provider."""
import importlib.util
import io
import tempfile
import unittest

from streamredact_adapter.cli import main

CONFIG = """guardrails:
  - guardrail_name: streamredact
    litellm_params:
      guardrail: streamredact_adapter.litellm.StreamRedactGuardrail
      mode: [pre_call, post_call]
      default_on: true
      dlp_patterns: ['PRIVATE']
      dlp_action: block
"""


@unittest.skipUnless(importlib.util.find_spec("yaml"), "requires PyYAML")
class PreflightTests(unittest.TestCase):
    def test_offline_rollout(self):
        for config, code in (
            (CONFIG, 0), (CONFIG + "      dlp_join_tool_results: true", 0),
            (CONFIG + "      dlp_join_tool_results: 1", 2), (CONFIG.replace("block", "mask"), 0),
            (CONFIG.replace("true", "false"), 2), (CONFIG.replace(", post_call", ""), 2),
            (CONFIG.replace("PRIVATE", "PRIVATE("), 2), (CONFIG.replace("block", "report"), 2),
            (CONFIG + "      default_on: true", 2), (CONFIG + "      dlp_policy_file: /private/file", 2),
            (CONFIG + "      dlp_typo: true", 2), (CONFIG + "include: other", 2),
        ):
            with tempfile.NamedTemporaryFile() as tmp:
                tmp.write(config.encode())
                tmp.flush()
                out, err = io.StringIO(), io.StringIO()
                self.assertEqual(main(["validate-litellm", tmp.name], out, err), code, config)
                self.assertNotIn("PRIVATE", out.getvalue() + err.getvalue())


if __name__ == "__main__":
    unittest.main()
