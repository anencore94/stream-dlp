"""Review committed changes with read-only Git operations. See docs/review.md."""

import argparse
import os
import re
import subprocess
from pathlib import Path

# Match recognizable credential formats. Never print the matching source line.
CREDENTIAL = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
    r"|\b(?:gh[pousr]_[a-zA-Z0-9]{36,}|github_pat_[a-zA-Z0-9_]{40,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}|sk-(?:proj-|svcacct-)?[a-zA-Z0-9_-]{32,})\b"
)
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
ACTION = re.compile(r"""^\s*(?:-\s*)?["']?uses["']?:\s*["']?([^"'\s#]+)""")
TEST = re.compile(r"(?:^|/)(?:test_[^/]+\.py|verify(?:_wheel)?\.py|bifrost_runtime\.py)$")


def git(*args):
    return subprocess.check_output(["git", "--literal-pathspecs", *args], stdin=subprocess.DEVNULL)


def commit(revision):
    return git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()


def changes(base, head):
    diff = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color")
    files = git(*diff, "--name-only", "-z", base, head, "--").split(b"\0")
    for item in files:
        if not item:
            continue
        path = os.fsdecode(item)
        # A PR can set -diff in .gitattributes. Always inspect code, guides and workflow text.
        flags = ("--text",) if path.endswith((".py", ".pyi", ".rs", ".md", ".yml", ".yaml")) else ()
        patch = git(*diff, *flags, "-U0", base, head, "--", path)
        number = None
        for raw in patch.split(b"\n"):
            line = raw.decode("utf-8", "replace")
            if match := HUNK.match(line):
                number = int(match[1])
            elif number is not None and line.startswith(("+", "-")):
                yield path, max(number, 1), line[0] == "+", line[1:]
                if line.startswith("+"):
                    number += 1


def workflow_issues(line):
    if line.lstrip().startswith("#"):
        return
    if re.search(r"\bpull_request_target\b", line.split("#", 1)[0]):
        yield "Use pull_request for untrusted code. Avoid pull_request_target."
    if re.search(r"""["']?permissions["']?:\s*["']?write-all\b""", line):
        yield "Replace write-all with the minimum explicit permissions."
    action = ACTION.match(line)
    if action and not (action[1].startswith("./") or re.search(r"(?:@[a-fA-F0-9]{40}|@sha256:[a-fA-F0-9]{64})$", action[1])):
        yield "Pin remote actions to a full commit SHA and container images to a digest."


def findings(base, head, *, initial=False):
    runtime = {}
    tested = set()
    docs = False
    reported = set()
    for path, number, added, line in changes(base, head):
        if added:
            if CREDENTIAL.search(line) and path not in reported:
                reported.add(path)
                yield path, number, "Possible credential. Remove it and rotate any exposed secret."
            if path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")):
                for message in workflow_issues(line):
                    yield path, number, message
        stripped = line.strip()
        if initial or not stripped or stripped.startswith(("//", "# ", "<!--")):
            continue
        if path.endswith((".py", ".pyi")) and stripped.startswith("#"):
            continue
        if path.startswith("bindings/go/") and path.endswith(".go"):
            package = f"Go ({Path(path).parent})"
            if path.endswith("_test.go"):
                if added:
                    tested.add(package)
            else:
                runtime.setdefault(package, (path, number))
        if (path.startswith("bindings/wasm/src/") and path.endswith(".rs")
                or path == "bindings/wasm/streamredact.mjs"):
            runtime.setdefault("WASM", (path, number))
        if added and path == "bindings/wasm/test.mjs":
            tested.add("WASM")
        if path.startswith(("bindings/hook-sdk/src/", "examples/private-policy/src/")) and path.endswith(".rs"):
            runtime.setdefault("Native hook", (path, number))
        if path.startswith("src/") and path.endswith(".rs"):
            runtime.setdefault("Rust", (path, number))
        if (path.startswith("bindings/python/src/") and path.endswith(".rs")
                or path.startswith("bindings/python/python/") and path.endswith((".py", ".pyi"))):
            runtime.setdefault("Python", (path, number))
        if not added:
            continue
        if path.startswith("tests/") and path.endswith(".rs"):
            tested.add("Rust")
        if (path.startswith("integration/") and TEST.search(path)
                and not stripped.startswith(("import ", "from "))):
            tested.add("Python")
            if path == "integration/optional/test_native_hook.py":
                tested.add("Native hook")
        if path in {"README.md", "bindings/python/README.md"} or (
            path.startswith(("integration/", "docs/")) and path.endswith(".md") and path != "docs/review.md"
        ):
            docs = True

    for component, (path, line) in runtime.items():
        if component not in tested:
            target = {"Rust": "tests/*.rs", "Native hook": "integration/optional/test_native_hook.py",
                      "WASM": "bindings/wasm/test.mjs",
                      "Python": "integration/test_*.py or the relevant integration suite"}.get(
                          component, "a *_test.go file in the same package")
            yield path, line, f"Include a {component} scenario test in {target} with the observable outcome."
        if not docs:
            yield path, line, "Document the caller, input and expected outcome of this scenario in a user guide."


def escape(value):
    return (value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            .replace(":", "%3A").replace(",", "%2C"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("head", nargs="?", default="HEAD")
    parser.add_argument("--pull-request", action="store_true")
    args = parser.parse_args()
    head = commit(args.head)
    initial = args.base == "0" * 40
    if initial:
        base = git("hash-object", "-t", "tree", "--stdin").decode().strip()
    else:
        base = commit(args.base)
        if args.pull_request:
            base = git("merge-base", base, head).decode().strip()

    errors = list(findings(base, head, initial=initial))
    for path, number, message in errors:
        print(f"::error file={escape(path)},line={number}::{message}")
    scope = "Initial tree (safety checks only)" if initial else f"`{base[:12]}..{head[:12]}`"
    summary = f"## Automated review\n\n{scope} — {len(errors)} finding(s).\n"
    print(summary)
    if output := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(output).open("a", encoding="utf-8") as stream:
            stream.write(summary)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
