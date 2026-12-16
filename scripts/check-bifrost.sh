#!/bin/sh
# Run the official v2.9.0 HTTP transport, verified against its published SHA-256.
set -eu
python=${1:?Pass a Python interpreter with the local StreamRedact gateway extra installed}
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
trap 'exit 1' HUP INT TERM
case "$(uname -s)-$(uname -m)" in
    Darwin-arm64) platform=darwin/arm64; hash=ca23ea49565a3408d0f92592b488477b4392eaa16d677d0edf53bc497b83a7a8 ;;
    Darwin-x86_64) platform=darwin/amd64; hash=1c3d77987ae7565b36c135f3792ccc0285706bf70bdd1373bb38de07068724b3 ;;
    Linux-aarch64) platform=linux/arm64; hash=460846bdc6eee48cddc324fbf747576c9327fb00a64ff8bc9bf80cd675947fc0 ;;
    Linux-x86_64) platform=linux/amd64; hash=9fe286f31069fb990d6ea96919cda0bf42fd8885174d1e8da003c79133e4a7b7 ;;
    *) echo "No pinned Bifrost binary for this platform" >&2; exit 1 ;;
esac
binary="$stage/bifrost-http"
if [ -n "${STREAMREDACT_BIFROST_BINARY:-}" ]; then
    cp "$STREAMREDACT_BIFROST_BINARY" "$binary"
else
    curl --proto '=https' --proto-redir '=https' -fsSL --retry 2 --max-time 300 \
        "https://downloads.getmaxim.ai/bifrost/v2.9.0/$platform/bifrost-http" -o "$binary"
fi
"$python" -I - "$binary" "$hash" <<'PY'
import hashlib
import sys

digest = hashlib.sha256()
with open(sys.argv[1], "rb") as artifact:
    for chunk in iter(lambda: artifact.read(1024 * 1024), b""):
        digest.update(chunk)
if digest.hexdigest() != sys.argv[2]:
    raise SystemExit("Unexpected Bifrost binary digest")
PY
chmod 700 "$binary"
"$python" -I "$root/integration/optional/bifrost_runtime.py" "$binary"
