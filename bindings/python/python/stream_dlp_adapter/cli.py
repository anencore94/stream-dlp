"""Scan files or standard input with built-in presets or a policy file.

    stream-dlp presets [NAME]
    stream-dlp scan [--preset NAME]... [--policy FILE] [--json] [PATH ...]

Findings name the rule, file, line, column and byte range. The matched bytes
are never printed. Exit status: 0 clean, 1 findings, 2 usage or policy error.
"""

import argparse
import json
import os
import sys
from pathlib import Path

from stream_dlp_native import CodeIndex, Scanner, preset_names, preset_rules

from .agent import _load_json
from .rules import expand_presets

_POLICY_FIELDS = {"dlp_patterns", "dlp_presets", "dlp_proximity", "dlp_luhn", "dlp_code_files", "dlp_code_width"}
_SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "target", ".venv", "venv", "__pycache__", ".tox"}
_MAX_FILE = 16 * 1024 * 1024
_MAX_FINDINGS = 1000


class _Rules:
    def __init__(self, presets, policy):
        data = {}
        if policy is not None:
            try:
                raw = Path(policy).read_bytes()
                if len(raw) > 1024 * 1024:
                    raise ValueError
                data = _load_json(raw.decode("utf-8"))
            except (OSError, ValueError, UnicodeError):
                raise ValueError("expected a readable UTF-8 JSON policy up to 1 MiB") from None
            if not isinstance(data, dict) or data.keys() - _POLICY_FIELDS:
                extra = sorted(data.keys() - _POLICY_FIELDS) if isinstance(data, dict) else []
                raise ValueError(f"unsupported policy field for scan: {', '.join(extra) or 'not an object'}")
        names = list(data.get("dlp_presets", [])) + [p for p in presets if p not in data.get("dlp_presets", [])]
        if not names and policy is None:
            raise ValueError("choose at least one --preset or a --policy file")
        patterns = data.get("dlp_patterns", [])
        proximity = data.get("dlp_proximity", [])
        if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
            raise ValueError("dlp_patterns must be a list of strings")
        if not isinstance(proximity, list) or not all(
            isinstance(r, list) and len(r) == 3 and isinstance(r[0], str) and isinstance(r[1], str)
            and type(r[2]) is int and r[2] >= 0 for r in proximity
        ):
            raise ValueError("dlp_proximity must be a list of [word, word, gap]")
        luhn = data.get("dlp_luhn", [])
        if not isinstance(luhn, list) or any(type(i) is not int or not 0 <= i < len(patterns) for i in luhn):
            raise ValueError("expected zero-based regex indices for dlp_luhn")
        patterns, luhn, self.names = expand_presets(names, patterns, luhn)
        self.names += [f"proximity/{i}" for i in range(len(proximity))]
        self.scanner = None
        if patterns or proximity:
            self.scanner = Scanner(patterns, [tuple(r) for r in proximity], luhn=luhn)
        self.code = None
        files = data.get("dlp_code_files")
        if files is not None:
            if not isinstance(files, list) or not files or not all(isinstance(f, str) for f in files):
                raise ValueError("dlp_code_files must be a non-empty list of paths")
            sources = [Path(f).read_bytes() for f in files]
            self.code = CodeIndex(sources, width=data.get("dlp_code_width", 64))
            self.code_names = [f"code/{Path(f).name}" for f in files]
        if self.scanner is None and self.code is None:
            raise ValueError("the policy has no rules")

    def findings(self, data):
        """Yield (rule name, start, end). Later matches restart after the previous one."""
        found = 0
        offset = 0
        while self.scanner is not None and offset < len(data) and found < _MAX_FINDINGS:
            hit = self.scanner.scan_chunks([data[offset:]])
            if hit is None:
                break
            rule, start, end = hit
            yield self.names[rule], offset + start, offset + end
            found += 1
            offset += max(end, start + 1)
        if self.code is not None:
            hit = self.code.scan_chunks([data])
            if hit is not None:
                rule, start, end = hit
                yield self.code_names[rule], start, end


def _position(data, offset):
    """One-based line and character column. Each invalid UTF-8 sequence counts as one column."""
    line_start = data.rfind(b"\n", 0, offset) + 1
    prefix = data[line_start:offset].decode("utf-8", errors="replace")
    return data.count(b"\n", 0, offset) + 1, len(prefix) + 1


def _paths(args):
    for name in args or ["-"]:
        if name == "-":
            yield "-"
            continue
        path = Path(name)
        if path.is_dir():
            for root, dirs, files in os.walk(path):
                dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
                for file in sorted(files):
                    yield str(Path(root) / file)
        else:
            yield name


def _scan(args, out, err):
    try:
        rules = _Rules(args.preset, args.policy)
    except (ValueError, OSError, TypeError) as exc:
        print(f"stream-dlp: {exc}", file=err)
        return 2
    total = 0
    problems = 0
    for name in _paths(args.paths):
        try:
            if name == "-":
                data = sys.stdin.buffer.read(_MAX_FILE + 1)
            else:
                with open(name, "rb") as file:
                    data = file.read(_MAX_FILE + 1)
        except OSError as exc:
            print(f"stream-dlp: {name}: {exc.strerror}", file=err)
            problems += 1
            continue
        if len(data) > _MAX_FILE:
            print(f"stream-dlp: {name}: skipped, larger than 16 MiB", file=err)
            problems += 1
            continue
        for rule, start, end in rules.findings(data):
            total += 1
            line, column = _position(data, start)
            if args.json:
                out.write(json.dumps({"path": name, "rule": rule, "line": line, "column": column,
                                      "start": start, "end": end}) + "\n")
            else:
                out.write(f"{name}:{line}:{column}: {rule} (bytes {start}-{end})\n")
    if not args.json:
        print(f"stream-dlp: {total} finding(s)", file=err)
    if total:
        return 1
    return 2 if problems else 0


def _presets(args, out, err):
    names = [args.name] if args.name else preset_names()
    for name in names:
        try:
            rules = preset_rules(name)
        except ValueError:
            print(f"stream-dlp: unknown preset {name!r}; choose from {', '.join(preset_names())}", file=err)
            return 2
        for rule, pattern, luhn in rules:
            suffix = "  [Luhn]" if luhn else ""
            out.write(f"{name}/{rule}{suffix}\n" if not args.patterns else f"{name}/{rule}\t{pattern}{suffix}\n")
    return 0


def main(argv=None, out=None, err=None):
    out = out or sys.stdout
    err = err or sys.stderr
    parser = argparse.ArgumentParser(prog="stream-dlp", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    scan = sub.add_parser("scan", help="scan files, directories or standard input")
    scan.add_argument("--preset", action="append", default=[], metavar="NAME",
                      help=f"built-in rule pack ({', '.join(preset_names())}); repeatable")
    scan.add_argument("--policy", metavar="FILE", help="JSON policy with dlp_patterns, dlp_presets and related fields")
    scan.add_argument("--json", action="store_true", help="print one JSON object per finding")
    scan.add_argument("paths", nargs="*", metavar="PATH", help="files or directories; '-' or none reads stdin")
    presets = sub.add_parser("presets", help="list built-in rules")
    presets.add_argument("name", nargs="?")
    presets.add_argument("--patterns", action="store_true", help="also print each regex")
    args = parser.parse_args(argv)
    if args.command == "scan":
        return _scan(args, out, err)
    return _presets(args, out, err)


if __name__ == "__main__":
    sys.exit(main())
