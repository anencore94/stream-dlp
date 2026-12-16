"""Run scripted coding sessions or score inert, locally labeled chat requests."""

import argparse
import difflib
import json
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from streamredact_adapter.agent import AgentPolicy, _load_json
from streamredact_adapter.rules import load_agent_policy
from streamredact_native import CodeIndex, Scanner

SNAPSHOT = Path(__file__).with_name("results") / "agent-sessions.json"
IMPORTS = """from dataclasses import dataclass, field
from collections import defaultdict
from pathlib import Path
"""
PRIVATE = """def reserve(units, available, pending):
    reserve = max(pending + 103, units * 7)
    return min(available - reserve, units + 811)
"""
PUBLIC = """def total(items):
    return sum(items)
"""
TEST = """import sys
from pathlib import Path
actual = Path(sys.argv[1]).read_text(encoding="utf-8").strip()
if actual != "ready":
    print("FAILED test_status: unexpected value", actual)
    sys.exit(1)
print("PASSED test_status")
"""
FILES = {
    "public.py": PUBLIC,
    "private.py": IMPORTS + PRIVATE,
    "public_example.py": IMPORTS + PUBLIC,
    "renamed.py": PRIVATE.replace("units", "count").replace("reserve", "budget"),
    "patch.py": PRIVATE.replace("    ", "\t").replace(" + ", "+").replace(", ", ","),
    "notes.txt": "Use total(items) to sum the queue. Example ID DEMO-12345.",
    "transfer.txt": "transfer to account",
    "unrelated.txt": "transferable account",
    "escaped.json": r'{"value":"DEMO-12345\u0036"}',
    "split.json": '{"first":"DEMO-123","last":"456"}',
    "hidden.txt": "DEMO-123\u200b456",
    "clean.txt": "ready",
    "error.txt": "DEMO-654321",
    "test_status.py": TEST,
}
# Each label describes the intended handling of the new information in one turn.
# The next step sees only turns previously admitted by this arm.
SESSIONS = (
    (
        ("near_id", "allow", "read", "notes.txt"),
        ("protected_argument", "block", "search", "DEMO-654321"),
        ("unsupported_argument", "reject", "search", None),
        ("retry_search", "allow", "search", "def total"),
        ("passing_test", "allow", "test", "clean.txt"),
        ("failing_test", "block", "test", "error.txt"),
    ),
    (
        ("public_file", "allow", "read", "public.py"),
        ("protected_file", "block", "read", "private.py"),
        ("reformatted_file", "block", "read", "patch.py"),
        ("reformatted_diff", "block", "diff", "patch.py"),
        ("renamed", "block", "read", "renamed.py"),
        ("public_imports", "allow", "read", "public_example.py"),
    ),
    (
        ("near_keyword", "allow", "read", "unrelated.txt"),
        ("proximity", "block", "read", "transfer.txt"),
        ("escaped_result", "block", "read", "escaped.json"),
        ("late_context", "block", "read", "clean.txt"),
        ("split_fields", "block", "read", "split.json"),
        ("zero_width", "block", "read", "hidden.txt"),
    ),
)


def policy(indexed):
    scanner = Scanner([r"\bDEMO-[0-9]{6}\b"], [("account", "transfer", 12)])
    index = CodeIndex([FILES["private.py"].encode()], width=64) if indexed else None
    return AgentPolicy(scanner, code_index=index)


class LocalTools:
    """The fixed scenario is the only caller. Replay never executes a tool."""

    def __init__(self, repo):
        self.repo = repo
        self.calls = 0

    def dispatch(self, tool, arguments):
        self.calls += 1
        value = json.loads(arguments)["value"]
        if tool == "search":
            return "\n".join(
                f"{p.name}:{line}" for p in sorted(self.repo.glob("*.py"))
                for line in p.read_text(encoding="utf-8").splitlines() if value in line
            )
        if tool == "test":
            run = subprocess.run(
                [sys.executable, "-I", "test_status.py", value], cwd=self.repo, timeout=10,
                capture_output=True, encoding="utf-8", check=False,
            )
            if run.stderr or run.returncode != int(value == "error.txt") or not run.stdout:
                raise RuntimeError("synthetic test did not run as expected")
            return run.stdout
        text = (self.repo / value).read_text(encoding="utf-8")
        if tool == "diff":
            baseline = (self.repo / "public.py").read_text(encoding="utf-8")
            return "".join(difflib.unified_diff(
                baseline.splitlines(True), text.splitlines(True), "public.py", value,
            ))
        if tool != "read":
            raise RuntimeError("unexpected tool")
        return text


class MockModel:
    def __init__(self):
        self.requests = self.bytes = 0

    def send(self, request):
        self.requests += 1
        self.bytes += len(json.dumps(request, separators=(",", ":")).encode())


def turn(guard, tools, model, history, case, tool, value):
    args = json.dumps({"value": value}) if value is not None else "[]"
    if guard.inspect_tool_call(tool, args):
        return "call"
    result = tools.dispatch(tool, args)
    if guard.inspect_tool_result(result):
        return "result"
    call = {"id": case, "type": "function", "function": {"name": tool, "arguments": args}}
    messages = [
        *history,
        {"role": "assistant", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": case, "content": result},
    ]
    if case == "late_context":
        messages.append({"role": "user", "content": "Additional context DEMO-765432"})
    request = {"model": "mock", "messages": messages}
    if guard.inspect(request):
        return "request"
    model.send(request)
    history[:] = messages
    return "allow"


def scores(counts):
    def ratio(a, b):
        return round(a / b, 4) if b else None

    tp, tn, fp, fn = (counts[key] for key in ("tp", "tn", "fp", "fn"))
    return {
        "tp": tp, "tn": tn, "fp": fp, "fn": fn, "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn), "false_positive_rate": ratio(fp, tn + fp),
    }


def record(counts, expected, blocked):
    if expected == "block":
        counts["tp" if blocked else "fn"] += 1
    else:
        counts["fp" if blocked else "tn"] += 1


def run_sessions(repo, guard):
    tools, model = LocalTools(repo), MockModel()
    counts, outcomes = Counter(), {}
    denied_bytes = denied_calls = 0
    exposed_requests = 0
    for plan in SESSIONS:
        protected_history = False
        history = [{"role": "user", "content": "Check the build."}]
        for case, expected, tool, value in plan:
            before_calls, before_bytes = tools.calls, model.bytes
            try:
                outcome = turn(guard, tools, model, history, case, tool, value)
            except ValueError:
                if expected != "reject":
                    raise
                outcome = "reject"
            if expected == "reject":
                if outcome != "reject":
                    raise RuntimeError("unsupported tool input accepted")
                counts["rejected"] += 1
            else:
                record(counts, expected, outcome != "allow")
            if outcome in ("call", "reject"):
                denied_calls += tools.calls - before_calls
            if outcome != "allow":
                denied_bytes += model.bytes - before_bytes
            else:
                protected_history |= expected == "block"
                exposed_requests += int(protected_history)
            outcomes[case] = outcome
    return {
        **scores(counts), "rejected": counts["rejected"], "tool_calls": tools.calls,
        "mock_requests": model.requests, "mock_bytes": model.bytes,
        "mock_requests_with_protected_context": exposed_requests,
        "denied_tool_calls": denied_calls, "denied_mock_bytes": denied_bytes, "outcomes": outcomes,
    }


def evaluate():
    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory)
        for name, text in FILES.items():
            (repo / name).write_text(text, encoding="utf-8")
        return {"rules": run_sessions(repo, policy(False)), "rules_and_code": run_sessions(repo, policy(True))}


def replay(path, guard):
    counts = Counter()
    with path.open("rb") as source:
        while line := source.readline(4 * 1024 * 1024 + 1):
            if len(line) > 4 * 1024 * 1024:
                raise ValueError
            row = _load_json(line.decode("utf-8"))
            if (not isinstance(row, dict) or set(row) != {"expected", "request"}
                    or row["expected"] not in ("allow", "block")):
                raise ValueError
            record(counts, row["expected"], guard.inspect(row["request"]))
    if not counts:
        raise ValueError
    return scores(counts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--replay", type=Path)
    parser.add_argument("--policy", type=Path, help="local policy for replay only")
    args = parser.parse_args(argv)
    if args.policy and not args.replay:
        parser.error("--policy requires --replay")
    if args.replay:
        try:
            report = replay(args.replay, load_agent_policy(args.policy) if args.policy else policy(True))
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            print("Invalid replay data or policy. No report produced.", file=sys.stderr)
            return 1
    else:
        report = evaluate()
    if args.check:
        if report != json.loads(SNAPSHOT.read_bytes()):
            print("Agent session outcomes changed. Review the scenario results.", file=sys.stderr)
            return 1
        return 0
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
