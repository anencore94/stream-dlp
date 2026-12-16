"""A platform team checks an installed policy against labeled agent cases."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


class EvaluateTests(unittest.TestCase):
    def run_cli(self, *args, data=b""):
        return subprocess.run([sys.executable, "-I", "-m", "streamredact_adapter.cli", "evaluate", *args],
                              input=data, capture_output=True, timeout=15)

    def test_evidence_hashes_input_bytes_and_requires_approved_policy(self):
        from hashlib import sha256
        data = b'{"expect":"block","result":"ORION"}\r\n'
        digest = sha256(self.policy.read_bytes()).hexdigest()
        args = ("--policy", self.policy, "-", "--evidence", "--expected-policy-sha256", digest)
        result = self.run_cli(*args, data=data)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["policy_sha256"], digest)
        self.assertEqual(report["cases_sha256"], sha256(data).hexdigest())
        self.assertTrue(report["tool_version"])
        self.assertTrue(report["timestamp_utc"].endswith("+00:00"))
        self.assertNotIn(b"ORION", result.stdout)
        self.policy.write_bytes(self.policy.read_bytes() + b" ")
        result = self.run_cli(*args, data=b"invalid")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"digest mismatch", result.stderr)
        self.assertFalse(result.stdout)

    def test_packaged_demo(self):
        result = self.run_cli("--demo", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["cases"], 8)
        self.assertEqual((report["correct_blocks"], report["correct_allows"]), (4, 4))
        self.assertEqual((report["misses"], report["false_alarms"]), (0, 0))
        self.assertEqual(report["mismatch_lines"], [])
        self.assertNotIn(b"quote_cents", result.stdout)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.policy = self.root / "private-policy.json"
        self.policy.write_text(json.dumps({"dlp_patterns": ["ORION"]}))

    def test_misses_and_false_alarms_gate_ci_without_printing_inputs(self):
        cases = [
            {"expect": "block", "tool": "search", "arguments": r'{"query":"O\u0052ION"}'},
            {"expect": "allow", "result": "ORION"},
            {"expect": "block", "result": "private company notes"},
            {"expect": "allow", "chat": {"messages": [{"role": "user", "content": "hello"}]}},
        ]
        file = self.root / "private-cases.jsonl"
        file.write_text("".join(json.dumps(case) + "\n" for case in cases))
        result = self.run_cli("--policy", self.policy, file, "--json")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual([report[key] for key in ("correct_blocks", "correct_allows", "misses", "false_alarms")],
                         [1, 1, 1, 1])
        self.assertEqual(report["mismatch_lines"], [2, 3])
        self.assertEqual((report["recall"], report["false_positive_rate"]), (0.5, 0.5))
        for value in (b"ORION", b"private", b"search", b"hello", b"notes"):
            self.assertNotIn(value, result.stdout + result.stderr)

    def test_missing_class_and_bounded_details(self):
        data = b'{"expect":"allow","result":"ORION"}\n' * 25
        run = self.run_cli("--policy", self.policy, "-", "--json", data=data)
        self.assertEqual(run.returncode, 1)
        report = json.loads(run.stdout)
        self.assertIsNone(report["recall"])
        self.assertEqual(report["false_alarms"], 25)
        self.assertEqual(report["mismatch_lines"], list(range(1, 21)))

    def test_bad_rows_are_errors_and_emit_no_partial_report(self):
        good = b'{"expect":"allow","result":"ordinary"}\n'
        for bad in (b'{}', b'\xff', b'{"expect":"allow","result":false}', b'{"private":',
                    b'{"expect":"block","result":"private","result":"other"}',
                    b'{"expect":"block","tool":"private","arguments":"{"}',
                    b'{"expect":"block","chat":{},"result":"private"}',
                    b'x' * (4 * 1024 * 1024 + 1)):
            with self.subTest(length=len(bad)):
                run = self.run_cli("--policy", self.policy, "-", "--json", data=good + bad)
                self.assertEqual((run.returncode, run.stdout), (2, b""))
                self.assertIn(b"line 2", run.stderr)
                self.assertNotIn(b"private", run.stderr)
        self.assertEqual(self.run_cli("--policy", self.policy, "-").returncode, 2)
        self.assertEqual(self.run_cli("--demo", "-").returncode, 2)
        self.policy.write_text('{"dlp_patterns":["private("]}')
        run = self.run_cli("--policy", self.policy, "-", data=good)
        self.assertEqual(run.returncode, 2)
        self.assertNotIn(b"private", run.stderr)


if __name__ == "__main__":
    unittest.main()
