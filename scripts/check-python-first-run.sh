#!/bin/sh
# Run against a candidate installed in the selected environment, without gateway extras.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
python=${1:-python3}
"$python" -I -m streamredact --version
"$python" -I "$root/integration/test_stream_filter.py" -v
"$python" -I "$root/scripts/check-request-mask.py"
for suite in test_cli_entrypoints test_redact_check test_chunk_iterators; do
    "$python" -I "$root/integration/optional/$suite.py" -v
done
"$python" -I "$root/integration/optional/test_python_guide.py" -v
