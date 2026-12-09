#!/bin/sh
# Exercise a separately installed Python distribution against only the test fixtures.
set -eu
python=$("${1:?provide the installed Python executable}" -I -c 'import sys; print(sys.executable)')
shift
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
trap 'exit 1' HUP INT TERM
unset PYTHONPATH
# The public verifier can pass pip's JSON report. Resolve its path before changing cwd.
if [ "$#" -eq 2 ] && [ "$1" = --pip-report ]; then
    report=$("$python" -I -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve(strict=True))' "$2")
    set -- --pip-report "$report"
fi
mkdir "$stage/fixtures" "$stage/optional"
cp "$root"/integration/optional/bifrost_runtime.py "$stage/optional/"
cp "$root"/integration/test_*.py "$root"/integration/verify.py "$root"/integration/verify_wheel.py \
    "$root"/integration/litellm.example.yaml "$root"/integration/gateway-policy.json "$stage/"
cp "$root"/integration/fixtures/*.py "$stage/fixtures/"
cd "$stage"
"$python" -I -m pip check
"$python" -E -s verify_wheel.py "$@"
for suite in test_*.py; do
    "$python" -E -s "$suite" -v
done
