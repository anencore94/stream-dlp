#!/bin/sh
# macOS only. Run from the repository root after building the release example.
set -eu
for size in 1 16 64; do
  for trial in 1 2 3; do
    echo "MiB=$size run=$trial"
    python3 -I - "$size" <<'PY' | /usr/bin/time -l target/release/examples/json_stream >/dev/null
import sys
out = sys.stdout.buffer
out.write(b'{"messages":[{"content":"')
for _ in range(16 * int(sys.argv[1])):
    out.write(b'Logs OK.' * 8192)
out.write(b'"}]}')
PY
  done
done
