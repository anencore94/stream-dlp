#!/bin/sh
# Run from the repository root on Apple silicon with an audited candidate wheel.
set -eu
py=${STREAMREDACT_TEST_PYTHON:-python3.12}
archive=$("$py" -I examples/playground/pack.py)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cp "$archive" "$stage/first.zip"
"$py" -I examples/playground/pack.py >/dev/null
cmp "$stage/first.zip" "$archive"
"$py" -I -m zipfile -e "$archive" "$stage"
cd "$stage/$(basename "$archive" .zip)"
shasum -a 256 -c SHA256SUMS
"$py" -I -m venv .venv
.venv/bin/python -I -m pip --isolated install --no-index --no-deps wheels/*.whl
.venv/bin/streamredact evaluate --demo --json > demo.json
.venv/bin/streamredact evaluate --policy policy.json cases.jsonl --json > complete.json
result=0
.venv/bin/streamredact evaluate --policy incomplete.json cases.jsonl --json > regression.json || result=$?
test "$result" = 1
.venv/bin/python -I - <<'PY'
import json
from importlib.metadata import version
from pathlib import Path

assert Path.cwd().name == f"StreamRedact-Pilot-{version('streamredact')}-macOS-arm64"
for name, expected in (
    ("demo", (8, 4, 4, 0, 0, [])),
    ("complete", (4, 2, 2, 0, 0, [])),
    ("regression", (4, 1, 2, 1, 0, [2])),
):
    report = json.loads(Path(name + ".json").read_bytes())
    actual = tuple(report[key] for key in (
        "cases", "correct_blocks", "correct_allows", "misses", "false_alarms", "mismatch_lines"
    ))
    assert actual == expected, (name, actual)
    print(name, actual)
PY
