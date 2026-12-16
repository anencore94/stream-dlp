"""Regression cases for the read-only review of an actual Git diff."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REVIEW = Path(__file__).with_name("review_changes.py").resolve()
GATEWAY = "bindings/python/python/streamredact_adapter/gateway.py"
SCENARIO = "A request ending in a restricted ID sends zero provider bytes."
TEST = "def test_denied():\n    assert upstream.received == 0\n"


class ReviewTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.repo = Path(root.name)
        self.git("init", "-q")
        self.base = self.commit({"README.md": "# Test\n", GATEWAY: "def inspect(): return True\n"})

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def commit(self, files):
        for path, data in files.items():
            source = self.repo / path
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(data, encoding="utf-8")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "--no-gpg-sign", "-qm", "scenario")
        return self.git("rev-parse", "HEAD")

    def review(self, base=None, *, fails=False, pr=False):
        env = {**os.environ, "GITHUB_STEP_SUMMARY": str(self.repo / "summary")}
        command = [sys.executable, "-I", str(REVIEW), base or self.base, "HEAD"]
        if pr:
            command.append("--pull-request")
        result = subprocess.run(command, cwd=self.repo, env=env, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, int(fails), result.stdout + result.stderr)
        self.assertIn("Automated review", (self.repo / "summary").read_text())
        return result.stdout

    def test_embedding_requires_tests_in_each_host(self):
        self.commit({"bindings/go/kagent/model.go": "package guard",
                     "bindings/go/bifrost/plugin_test.go": "package plugin",
                     "bindings/wasm/streamredact.mjs": "export function check() {}",
                     "docs/go-wasm.md": SCENARIO})
        findings = self.review(fails=True)
        self.assertIn("same package", findings)
        self.assertIn("bindings/wasm/test.mjs", findings)
        self.commit({"bindings/go/kagent/model_test.go": "package guard",
                     "bindings/wasm/test.mjs": "assert.equal(check(), false)"})
        self.review()

    def test_allowed_gateway_with_scenario_and_test(self):
        self.commit({GATEWAY: "def inspect(): return False\n", "integration/README.md": SCENARIO,
                     "integration/test_gateway.py": TEST})
        self.assertNotIn("::error", self.review())

    def test_no_scenario_or_test(self):
        self.commit({GATEWAY: "def inspect(): return False\n", "integration/test_gateway.py": "# TODO\n"})
        out = self.review(fails=True)
        self.assertIn(f"file={GATEWAY},line=1", out)
        self.assertIn("scenario", out)
        self.assertIn("test", out)

    def test_private_sdk_needs_installed_extension_coverage(self):
        path = "bindings/hook-sdk/src/lib.rs"
        self.commit({path: "pub struct NativeHook;\n", "docs/native-hooks.md": SCENARIO,
                     "integration/test_gateway.py": TEST})
        self.assertIn("integration/optional/test_native_hook.py", self.review(fails=True))
        self.commit({"integration/optional/test_native_hook.py": TEST})
        self.assertNotIn("::error", self.review())

    def test_python_only_test_cannot_cover_rust_change(self):
        self.commit({"src/lib.rs": "pub fn run() {}\n", "docs/reader.md": SCENARIO,
                     "integration/test_gateway.py": TEST})
        self.assertIn("tests/*.rs", self.review(fails=True))

    def test_rename_and_deletion_cannot_hide_runtime_changes(self):
        (self.repo / GATEWAY).unlink()
        self.commit({"docs/reader.md": SCENARIO})
        self.assertIn("test", self.review(fails=True))

    def test_documentation_or_comments_alone(self):
        self.commit({GATEWAY: "# Guard the request.\ndef inspect(): return True\n",
                     "docs/use.md": SCENARIO})
        self.review()
        self.review("0" * 40)

    def test_credential_annotation_never_copies_secret_or_embedded_commands(self):
        fake = "ghp_" + "X" * 36
        self.commit({"notes,12:%\n::warning::injected.txt": f"public\nkey = '{fake}'\n"})
        out = self.review(fails=True)
        self.assertNotIn(fake, out)
        self.assertNotIn("\n::warning", out)
        self.assertIn("%2C12%3A%25%0A", out)
        self.assertIn("line=2", out)

    def test_attributes_cannot_hide_a_runtime_file(self):
        self.commit({".gitattributes": "*.py -diff\n", GATEWAY: "def inspect(): return False\n",
                     "integration/test_gateway.py": "#TODO\nimport unittest\n"})
        self.assertIn("scenario test", self.review(fails=True))

    def test_pinned_workflow_and_initial_tree(self):
        self.commit({".github/workflows/ci.yml": "on: [pull_request]\npermissions:\n  contents: read\n"
                     "jobs:\n  check:\n    steps:\n    - uses: actions/checkout@" + "1" * 40 + "\n"})
        self.review()
        self.commit({"docs/demo.md": "-----BEGIN " + "OPENSSH PRIVATE KEY-----\n"})
        self.assertIn("credential", self.review("0" * 40, fails=True))

    def test_rust_and_python_evidence_are_independent(self):
        self.commit({"src/lib.rs": "pub fn run() {}\n", "tests/chunks.rs": "#[test]\nfn scenario() {}\n",
                     GATEWAY: "def inspect(): return False\n", "README.md": SCENARIO,
                     "integration/optional/bifrost_runtime.py": "assert provider.received == 0\n"})
        self.review()

    def test_workflow_regressions(self):
        self.commit({".github/workflows/build.yml": "on: [pull_request_target]\npermissions: write-all\n"
                     "jobs:\n  check:\n    steps:\n    - uses: actions/checkout@v6\n"})
        out = self.review(fails=True)
        self.assertIn("pull_request_target", out)
        self.assertIn("write-all", out)
        self.assertIn("commit SHA", out)

    def test_merge_base_excludes_unrelated_base_changes(self):
        branch = self.git("branch", "--show-current")
        self.git("checkout", "-qb", "feature")
        self.commit({"docs/reader.md": SCENARIO})
        self.git("checkout", "-q", branch)
        advanced = self.commit({"src/lib.rs": "pub fn run() {}\n"})
        self.git("checkout", "-q", "feature")
        self.review(advanced, pr=True)


if __name__ == "__main__":
    unittest.main()
