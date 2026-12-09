"""Exercise local tool dispatch, transcript delivery and inert labeled replay."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_sessions as sessions


class AgentSessionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = sessions.evaluate()

    def test_each_boundary_stops_delivery_and_clean_retry_succeeds(self):
        for arm in self.report.values():
            outcomes = arm["outcomes"]
            self.assertEqual(outcomes["protected_argument"], "call")
            self.assertEqual(outcomes["unsupported_argument"], "reject")
            self.assertEqual(outcomes["retry_search"], "allow")
            self.assertEqual(outcomes["failing_test"], "result")
            self.assertEqual(outcomes["passing_test"], "allow")
            self.assertEqual(outcomes["late_context"], "request")
            self.assertEqual(arm["tool_calls"], len(outcomes) - 2)
            self.assertEqual(arm["mock_requests"], arm["tn"] + arm["fn"])
            self.assertGreater(arm["mock_bytes"], 0)
            self.assertGreaterEqual(arm["mock_requests_with_protected_context"], arm["fn"])
            self.assertEqual(arm["denied_mock_bytes"], 0)
            self.assertEqual(arm["denied_tool_calls"], 0)
            self.assertEqual(arm["rejected"], 1)

    def test_code_index_tradeoffs_and_known_misses(self):
        base = self.report["rules"]
        indexed = self.report["rules_and_code"]
        self.assertGreater(indexed["tp"], base["tp"])
        self.assertGreater(indexed["fp"], base["fp"])
        self.assertGreater(base["mock_requests_with_protected_context"], base["fn"])
        for case in ("protected_file", "reformatted_file"):
            self.assertEqual(base["outcomes"][case], "allow")
            self.assertEqual(indexed["outcomes"][case], "result")
        self.assertEqual(indexed["outcomes"]["public_imports"], "result")
        for case in ("renamed", "split_fields", "zero_width", "reformatted_diff"):
            self.assertEqual(indexed["outcomes"][case], "allow")
        self.assertEqual(indexed["outcomes"]["escaped_result"], "result")

    def test_replay_never_executes_a_tool_and_supports_local_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "cases.jsonl"
            config = root / "policy.json"
            config.write_text(json.dumps({"dlp_patterns": ["SAMPLE"]}), encoding="utf-8")
            request = {"messages": [{"role": "assistant", "tool_calls": [{
                "type": "function", "id": "call_1",
                "function": {"name": "invented_tool", "arguments": '{"value":"SAMPLE"}'},
            }]}]}
            path.write_text(json.dumps({"expected": "block", "request": request}), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(sessions.main(["--replay", str(path), "--policy", str(config)]), 0)
            self.assertEqual(json.loads(out.getvalue())["tp"], 1)

    def test_empty_duplicate_unsupported_and_oversized_replay_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.jsonl"
            for data in (
                b"", b'{"expected":"allow","expected":"block","request":{}}',
                b'{"expected":"allow","request":{"messages":[]}}',
                b" " * (4 * 1024 * 1024 + 1),
            ):
                path.write_bytes(data)
                with self.assertRaises(ValueError):
                    sessions.replay(path, sessions.policy(False))

    def test_replay_prints_only_aggregates_and_refuses_invalid_labels(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.jsonl"
            private = "LOCAL_SAMPLE_DO_NOT_LOG"
            row = {"expected": "allow", "request": {"messages": [{"role": "user", "content": private}]}}
            path.write_text(json.dumps(row) + "\n", encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                self.assertEqual(sessions.main(["--replay", str(path)]), 0)
                row["expected"] = private
                path.write_text(json.dumps(row), encoding="utf-8")
                self.assertNotEqual(sessions.main(["--replay", str(path)]), 0)
            self.assertEqual(json.loads(stdout.getvalue())["tn"], 1)
            self.assertNotIn(private, stdout.getvalue() + stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
