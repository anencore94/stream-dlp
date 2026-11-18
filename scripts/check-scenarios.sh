#!/bin/sh
# Requires stable Rust (cargo) and CPython 3.12 with venv and pip.
# Set STREAM_DLP_TEST_PYTHON to select an interpreter other than python3.12.
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
trap 'exit 1' HUP INT TERM

(
    cd "$root"
    cargo test --locked --release -p stream-dlp
    cargo test --locked --release -p stream-dlp-python --lib
)

"${STREAM_DLP_TEST_PYTHON:-python3.12}" -I -m venv "$stage/venv"
python="$stage/venv/bin/python"
cd "$stage"
PIP_CONFIG_FILE=/dev/null "$python" -I -m pip --isolated --require-virtualenv install \
    --config-settings=maturin.build-args=--locked \
    "$root/bindings/python[litellm]" 'litellm[proxy]==1.110.0'
"$python" -E -s "$root/integration/test_stream.py"
"$python" -E -s "$root/integration/verify_wheel.py"
"$python" -E -s "$root/integration/test_chat_decoder.py" -v
"$python" -E -s "$root/integration/test_ingress_asgi.py" -v
"$python" -E -s "$root/integration/test_chat_ingress.py" -v
