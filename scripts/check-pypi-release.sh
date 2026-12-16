#!/bin/sh
# Exercise the public wheel outside the checkout using synthetic traffic.
set -eu

version=${1:?provide the published stream-dlp version}
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
trap 'exit 1' HUP INT TERM
unset PYTHONPATH
"${STREAM_DLP_TEST_PYTHON:-python3.12}" -I -m venv "$stage/venv"
python="$stage/venv/bin/python"
cd "$stage"
case "$version" in
    0.1.*) extras=litellm; proxy=1.110.0 ;;
    *) extras=litellm,gateway,signed-approval; proxy=1.113.0 ;;
esac
PIP_CONFIG_FILE=/dev/null "$python" -I -m pip --isolated --require-virtualenv \
    --disable-pip-version-check install --quiet --no-cache-dir --only-binary=stream-dlp \
    --index-url https://pypi.org/simple --report pip-report.json \
    "stream-dlp[$extras]==$version" "litellm[proxy]==$proxy"
case "$version" in
    0.1.2|0.1.3)
        cp "$root"/integration/verify_wheel.py "$root"/integration/verify.py \
            "$root"/integration/litellm.example.yaml "$stage/"
        "$python" -I -m pip check
        if [ "$version" = 0.1.3 ]; then
            "$python" -I "$root/integration/test_stream.py" -v
        fi
        "$python" -E -s verify_wheel.py --pip-report "$stage/pip-report.json"
        ;;
    *)
        "$root/scripts/check-installed-scenarios.sh" "$python" --pip-report "$stage/pip-report.json"
        ;;
esac
