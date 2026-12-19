#!/bin/sh
# Run with a Python environment containing the optional file adapters' dependencies.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
if [ -z "${MEDIA_TESSDATA:-}" ]; then
    MEDIA_TESSDATA=$stage
    curl --retry 3 -fsSL https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/87416418657359cb625c412a48b6e1d6d41c29bd/eng.traineddata -o "$stage/eng.traineddata"
fi
export MEDIA_TESSDATA
"${1:-python3}" -I - "$MEDIA_TESSDATA/eng.traineddata" <<'PY'
from hashlib import sha256
from pathlib import Path
import sys
if sha256(Path(sys.argv[1]).read_bytes()).hexdigest() != '7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2':
    raise SystemExit("unexpected English OCR model")
PY
"${1:-python3}" -I "$root/integration/optional/test_media.py" -v
