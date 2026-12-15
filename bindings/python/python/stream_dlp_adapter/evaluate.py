"""Replay labeled agent inputs locally. Reports contain counts and line numbers only."""

import json
import sys
from contextlib import nullcontext
from pathlib import Path

from .agent import _load_json
from .rules import _compile_rules, load_agent_policy

_DEMO = Path(__file__).with_name("pilot")
_MAX_LINE = 4 * 1024 * 1024
_MAX_DETAILS = 20


def _inspect(policy, row):
    if not isinstance(row, dict) or row.get("expect") not in ("allow", "block"):
        raise ValueError
    if row.keys() == {"expect", "tool", "arguments"}:
        return policy.inspect_tool_call(row["tool"], row["arguments"])
    if row.keys() == {"expect", "result"}:
        return policy.inspect_tool_result(row["result"])
    if row.keys() == {"expect", "chat"}:
        return policy.inspect(row["chat"])
    raise ValueError


def evaluate(policy, stream):
    correct_blocks = correct_allows = misses = false_alarms = count = 0
    mismatch_lines = []
    while raw := stream.readline(_MAX_LINE + 1):
        count += 1
        try:
            if len(raw) > _MAX_LINE:
                raise ValueError
            row = _load_json(raw.decode("utf-8"))
            blocked = _inspect(policy, row)
        except (ValueError, TypeError, OverflowError, RecursionError):
            raise ValueError(f"invalid or unsupported case at line {count}") from None
        if blocked == (row["expect"] == "block"):
            if blocked:
                correct_blocks += 1
            else:
                correct_allows += 1
        else:
            if blocked:
                false_alarms += 1
            else:
                misses += 1
            if len(mismatch_lines) < _MAX_DETAILS:
                mismatch_lines.append(count)
    if not count:
        raise ValueError("expected at least one labeled case")
    positives = correct_blocks + misses
    negatives = correct_allows + false_alarms
    return {
        "cases": count, "correct_blocks": correct_blocks, "correct_allows": correct_allows,
        "misses": misses, "false_alarms": false_alarms, "mismatch_lines": mismatch_lines,
        "recall": correct_blocks / positives if positives else None,
        "false_positive_rate": false_alarms / negatives if negatives else None,
    }


def run(args, out, err):
    if (args.demo and args.cases is not None) or (args.policy is not None and not args.cases):
        print("stream-dlp: use --demo alone or --policy FILE with a JSONL path or '-'", file=err)
        return 2
    try:
        if args.demo:
            settings = json.loads((_DEMO / "policy.json").read_text(encoding="utf-8"))
            settings["dlp_code_files"] = [str(_DEMO / name) for name in settings["dlp_code_files"]]
            policy = _compile_rules({**settings, "dlp_agent_mode": True})
            path = _DEMO / "cases.jsonl"
        else:
            policy = load_agent_policy(args.policy)
            path = args.cases
    except (OSError, ValueError, TypeError, OverflowError):
        print("stream-dlp: could not load the evaluation policy", file=err)
        return 2
    try:
        source = nullcontext(sys.stdin.buffer) if path == "-" else open(path, "rb")
        with source as stream:
            report = evaluate(policy, stream)
    except OSError:
        print("stream-dlp: could not read the cases file", file=err)
        return 2
    except ValueError as exc:
        print(f"stream-dlp: {exc}", file=err)
        return 2

    if args.json:
        print(json.dumps(report), file=out)
    else:
        print("Stream DLP · " + ("synthetic demo" if args.demo else "local policy evaluation"), file=out)
        print(f"{report['cases']} cases · {report['correct_blocks']} correct blocks · "
              f"{report['correct_allows']} correct allows · {report['misses']} misses · "
              f"{report['false_alarms']} false alarms", file=out)
        if report["mismatch_lines"]:
            print("First mismatched lines:", *report["mismatch_lines"], file=out)
    return int(bool(report["mismatch_lines"]))
