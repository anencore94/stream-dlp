"""Replay labeled agent inputs locally. Reports contain counts and line numbers only."""

import json
from hashlib import sha256
from datetime import datetime, timezone
from importlib.metadata import version
import sys
from contextlib import nullcontext
from pathlib import Path

from .agent import _load_json
from .approval import bundle_digest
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


def evaluate(policy, stream, *, digest=None):
    correct_blocks = correct_allows = misses = false_alarms = count = 0
    mismatch_lines = []
    while raw := stream.readline(_MAX_LINE + 1):
        if digest is not None:
            digest.update(raw)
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
        print("streamredact: use --demo alone or --policy FILE with a JSONL path or '-'", file=err)
        return 2
    sources = []
    policy_hash = sha256()
    cases_hash = sha256() if args.evidence else None
    try:
        if args.demo:
            raw = (_DEMO / "policy.json").read_bytes()
            policy_hash.update(raw)
            settings = json.loads(raw)
            settings["dlp_code_files"] = [str(_DEMO / name) for name in settings["dlp_code_files"]]
            policy = _compile_rules({**settings, "dlp_agent_mode": True}, sources=sources)
            path = _DEMO / "cases.jsonl"
        else:
            policy = load_agent_policy(args.policy, digest=policy_hash, sources=sources)
            path = args.cases
    except (OSError, ValueError, TypeError, OverflowError):
        print("streamredact: could not load the evaluation policy", file=err)
        return 2
    if args.expected_policy_sha256 is not None and args.expected_policy_sha256.lower() != policy_hash.hexdigest():
        print("streamredact: policy digest mismatch", file=err)
        return 2
    try:
        source = nullcontext(sys.stdin.buffer) if path == "-" else open(path, "rb")
        with source as stream:
            report = evaluate(policy, stream, digest=cases_hash)
    except OSError:
        print("streamredact: could not read the cases file", file=err)
        return 2
    except ValueError as exc:
        print(f"streamredact: {exc}", file=err)
        return 2

    if args.evidence:
        report.update(bundle_sha256=bundle_digest(policy_hash.hexdigest(), sources), reference_count=len(sources),
                      policy_sha256=policy_hash.hexdigest(), cases_sha256=cases_hash.hexdigest(),
                      tool_version=version("streamredact"), timestamp_utc=datetime.now(timezone.utc).isoformat())
    if args.json or args.evidence:
        print(json.dumps(report), file=out)
    else:
        print("StreamRedact · " + ("synthetic demo" if args.demo else "local policy evaluation"), file=out)
        print(f"{report['cases']} cases · {report['correct_blocks']} correct blocks · "
              f"{report['correct_allows']} correct allows · {report['misses']} misses · "
              f"{report['false_alarms']} false alarms", file=out)
        if report["mismatch_lines"]:
            print("First mismatched lines:", *report["mismatch_lines"], file=out)
    return int(bool(report["mismatch_lines"]))
