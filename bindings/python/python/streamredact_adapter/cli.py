"""Redact a byte stream, inspect files or evaluate policies locally.

    streamredact redact (--pattern REGEX | --preset NAME | --policy FILE)
    streamredact evaluate (--demo | --policy FILE CASES) [--json]
    streamredact presets [NAME]
    streamredact scan [--preset NAME]... [--policy FILE] [--json] [PATH ...]

Scan findings report locations without printing matched bytes. A scan returns
0 for clean input and 1 for findings. Redaction returns 0 after successful
filtering, including when it removes matches. Invalid settings return 2.
"""

import argparse
import codecs
import io
import json
import os
import sys
from pathlib import Path

from streamredact_native import preset_names, preset_rules

from .findings import FIELDS, NamedRules, redaction_scanner
from .rules import PolicyFileError, read_policy

_SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "target", ".venv", "venv", "__pycache__", ".tox"}
_MAX_FILE = 16 * 1024 * 1024


def _preset_hint():
    return f"unknown preset; choose from {', '.join(preset_names())}"


def _rules(presets, policy):
    settings = read_policy(policy) if policy is not None else {}
    if not presets and policy is None:
        raise PolicyFileError("choose at least one --preset or a --policy file")
    if settings.keys() - FIELDS:
        hint = "dlp_cross_turn is for agent policies. " if "dlp_cross_turn" in settings else ""
        raise PolicyFileError(hint + "Supported scan keys: " + ", ".join(sorted(FIELDS)))
    names = settings.get("dlp_presets", [])
    if not isinstance(names, list):
        raise PolicyFileError("dlp_presets must be a list of distinct preset names")
    if presets:
        names = names + [p for p in dict.fromkeys(presets) if p not in names]
        settings["dlp_presets"] = names
    if names:
        known = preset_names()
        if any(name not in known for name in names):
            raise PolicyFileError(_preset_hint())
        if len(set(names)) != len(names):
            raise PolicyFileError("dlp_presets must contain distinct names")
    if not any(settings.get(key) for key in ("dlp_patterns", "dlp_presets", "dlp_proximity", "dlp_code_files")):
        raise PolicyFileError("the policy has no rules; add a pattern, preset, proximity pair or reference")
    return NamedRules(settings)


def _located(data, findings):
    """Count each prefix once. A final code finding may precede the regex hits."""
    line = column = 1
    previous = 0
    decoder = None
    for rule, start, end in findings:
        if start < previous:
            line = column = 1
            previous = 0
            decoder = None
        breaks = data.count(b"\n", previous, start)
        if breaks:
            line += breaks
            previous = data.rfind(b"\n", previous, start) + 1
            column = 1
            decoder = None
        if decoder is None:
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
        column += len(decoder.decode(data[previous:start]))
        # A hit can begin inside a code point. Decode the pending bytes as EOF
        # for this column only. Invalid prefixes can yield multiple replacements.
        pending, _ = decoder.getstate()
        yield rule, start, end, line, column + len(pending.decode("utf-8", "replace"))
        previous = start


def _paths(args, onerror):
    for name in args or ["-"]:
        if name == "-":
            yield "-"
            continue
        path = Path(name)
        try:
            directory = path.is_dir()
        except OSError as exc:
            onerror(exc)
            continue
        if directory:
            for root, dirs, files in os.walk(path, onerror=onerror):
                dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
                for file in sorted(files):
                    entry = str(Path(root) / file)
                    # Path normalizes "./-" to the stdin sentinel.
                    yield os.path.join(".", "-") if entry == "-" else entry
        else:
            yield name


def _scan(args, out, err):
    try:
        rules = _rules(args.preset, args.policy)
    except PolicyFileError as exc:
        print(f"streamredact: {exc}", file=err)
        return 2
    except OSError:
        print("streamredact: cannot read a reference in dlp_code_files; check paths and permissions", file=err)
        return 2
    except (ValueError, TypeError, OverflowError):
        print("streamredact: check scan rules, bounded regexes (1..1024 bytes), "
              "preset lists and code reference settings", file=err)
        return 2
    total = 0
    problems = 0

    def directory_error(exc):
        nonlocal problems
        print(f"streamredact: {exc.filename}: cannot inspect directory: {exc.strerror}", file=err)
        problems += 1

    for name in _paths(args.paths, directory_error):
        try:
            if name == "-":
                data = sys.stdin.buffer.read(_MAX_FILE + 1)
            else:
                with open(name, "rb") as file:
                    data = file.read(_MAX_FILE + 1)
        except OSError as exc:
            print(f"streamredact: {name}: {exc.strerror}", file=err)
            problems += 1
            continue
        if len(data) > _MAX_FILE:
            print(f"streamredact: {name}: skipped, larger than 16 MiB", file=err)
            problems += 1
            continue
        for rule, start, end, line, column in _located(data, rules.findings(data)):
            total += 1
            if args.json:
                out.write(json.dumps({"path": name, "rule": rule, "line": line, "column": column,
                                      "start": start, "end": end}) + "\n")
            else:
                out.write(f"{name}:{line}:{column}: {rule} (bytes {start}-{end})\n")
    if not args.json:
        print(f"streamredact: {total} finding(s)", file=err)
    if total:
        return 1
    return 2 if problems else 0


def _presets(args, out, err):
    names = [args.name] if args.name else preset_names()
    for name in names:
        try:
            rules = preset_rules(name)
        except ValueError:
            print(f"streamredact: {_preset_hint()}", file=err)
            return 2
        for rule, pattern, luhn in rules:
            suffix = "  [Luhn]" if luhn else ""
            out.write(f"{name}/{rule}{suffix}\n" if not args.patterns else f"{name}/{rule}\t{pattern}{suffix}\n")
    return 0


class _Version(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        from importlib.metadata import version

        print(f"streamredact {version('streamredact')}")
        parser.exit()


def _write_filtered(sink, data):
    """Drain each chunk before reading more. Only short writes need a view."""
    while data:
        written = sink.write(data)
        if type(written) is not int or not 0 < written <= len(data):
            raise OSError("invalid output write count")
        if written == len(data):
            break
        data = memoryview(data)[written:]
    sink.flush()


def main(argv=None, out=None, err=None, *, prog="streamredact"):
    process_stdout = argv is None and out is None
    out = out or sys.stdout
    err = err or sys.stderr
    parser = argparse.ArgumentParser(
        prog=prog, description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Try the offline demo with synthetic data:\n"
               "  %(prog)s evaluate --demo\n"
               "See pipe examples with %(prog)s redact --help.\n"
               "If the executable is missing from PATH, use python -m streamredact.",
    )
    parser.add_argument("--version", action=_Version, nargs=0, help="print the installed package version")
    sub = parser.add_subparsers(dest="command", required=True)
    redact = sub.add_parser("redact", help="filter one binary stdin field to stdout",
                            description="Delete matches by default. ASCII matching ignores case. "
                            "Use (?-i:ABC) for exact case. Regex width must be 1..1024 bytes. "
                            "Output may leave before EOF. Parse framed data first.",
                            formatter_class=argparse.RawDescriptionHelpFormatter,
                            epilog="Examples for a POSIX shell\n"
                                   "  %(prog)s --check --pattern 'DEMO-[0-9]{6}\\b'\n"
                                   "  printf 'DEMO-123456!' | %(prog)s --pattern 'DEMO-[0-9]{6}\\b' --replacement '[ID]'\n"
                                   "The second command writes [ID]! to stdout. Use --count for JSON on stderr.")
    reporting = redact.add_mutually_exclusive_group()
    reporting.add_argument("--check", action="store_true",
                           help="compile rules and validate the marker without reading stdin or writing stdout")
    reporting.add_argument("--count", action="store_true", help="report overlapping group count as JSON on stderr")
    redact.add_argument("--replacement", default="", help="literal UTF-8 marker, up to 128 bytes per group")
    redact.add_argument("--pattern", action="append", default=[], help="bounded byte regex (repeatable)")
    redact.add_argument("--preset", action="append", default=[], help="built-in preset (repeatable)")
    redact.add_argument("--policy", help="JSON rules file instead of inline rules")
    scan = sub.add_parser(
        "scan", help="scan files, directories or standard input",
        description="Report locations without printing matched bytes. Files over 16 MiB are skipped with an error.",
        epilog="Exit 0 for a clean scan, 1 for findings (even with read errors), "
               "2 for invalid settings or an incomplete scan without findings. Check stderr for skipped paths.",
    )
    scan.add_argument("--preset", action="append", default=[], metavar="NAME",
                      help=f"built-in rule pack ({', '.join(preset_names())}); repeatable")
    scan.add_argument("--policy", metavar="FILE", help="JSON policy with dlp_patterns, dlp_presets and related fields")
    scan.add_argument("--json", action="store_true", help="print one JSON object per finding")
    scan.add_argument("paths", nargs="*", metavar="PATH", help="files or directories; '-' or none reads stdin, './-' reads a file named '-'")
    presets = sub.add_parser("presets", help="list built-in rules")
    presets.add_argument("name", nargs="?")
    presets.add_argument("--patterns", action="store_true", help="also print each regex")
    evaluate = sub.add_parser("evaluate", help="replay labeled agent calls, tool results and Chat requests")
    source = evaluate.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", action="store_true", help="use the bundled synthetic policy and cases")
    source.add_argument("--policy", metavar="FILE", help="load a local agent policy")
    evaluate.add_argument("cases", nargs="?", metavar="CASES", help="labeled JSONL file, or '-' for stdin")
    evaluate.add_argument("--json", action="store_true", help="write one aggregate JSON report")
    evaluate.add_argument("--evidence", action="store_true", help="include file hashes, UTC time and version in JSON")
    evaluate.add_argument("--expected-policy-sha256", help="require this policy digest before reading cases")
    validate = sub.add_parser("validate-litellm", help="check the unified guardrail YAML offline")
    validate.add_argument("config")
    args = parser.parse_args(argv)
    if args.command == "validate-litellm":
        from .preflight import validate_config
        try:
            action = validate_config(args.config)
        except ImportError:
            print("streamredact: install PyYAML or the litellm extra", file=err)
            return 2
        except (ValueError, OSError, TypeError, OverflowError, RecursionError):
            print("streamredact: invalid unified configuration or rules (check modes and default_on)", file=err)
            return 2
        print(f"Unified policy compiled offline (request action {action}). Verify live routes separately.", file=out)
        return 0
    if args.command == "redact":
        if args.policy is not None and (args.pattern or args.preset):
            print("Use --policy alone or combine --pattern and --preset.", file=err)
            return 2
        if args.policy is None and not (args.pattern or args.preset):
            print("Choose --pattern, --preset or --policy. Try --pattern 'DEMO-[0-9]{6}'.", file=err)
            return 2
        try:
            marker = args.replacement.encode()
            if len(marker) > 128:
                raise ValueError
        except ValueError:
            print("Use a valid UTF-8 replacement of at most 128 bytes.", file=err)
            return 2
        try:
            settings = (read_policy(args.policy) if args.policy is not None else
                        {"dlp_patterns": args.pattern, "dlp_presets": args.preset})
            stream = redaction_scanner(settings).redactor(replacement=marker, count=args.count)
        except PolicyFileError as error:
            print(error, file=err)
            return 2
        if args.check:
            print("Redaction rules and marker are valid. No input read.", file=err)
            return 0
        try:
            sink = out.buffer
            # A failed BufferedWriter flush can retry at interpreter shutdown,
            # replacing our exit status with 120. The CLI already drains each chunk.
            if process_stdout and type(sink) is io.BufferedWriter:
                sink.flush()
                sink = sink.raw
            while True:
                chunk = sys.stdin.buffer.read1(65536)
                if chunk is None:
                    raise BlockingIOError("input would block")
                if not chunk:
                    break
                data = stream.push(chunk)
                if data:
                    _write_filtered(sink, data)
            _write_filtered(sink, stream.finish())
            if args.count:
                print(json.dumps({"groups": stream.replacements}), file=err)
        except OSError:
            print("redact stopped after an I/O error", file=err)
            return 2
        return 0
    if args.command == "evaluate":
        from .evaluate import run
        return run(args, out, err)
    if args.command == "scan":
        return _scan(args, out, err)
    return _presets(args, out, err)


if __name__ == "__main__":
    sys.exit(main())
