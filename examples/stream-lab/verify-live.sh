#!/usr/bin/env bash
# Read only. Fetch the Pages branch separately so this can verify a pinned ref.
set -euo pipefail
if [[ $# != 1 || ! $1 =~ ^[0-9a-f]{64}$ ]]; then
  echo 'Usage: bash examples/stream-lab/verify-live.sh SHA256_FROM_BYTE_LAB' >&2
  exit 2
fi
checker="$(dirname "$0")/verify-download.mjs"
if ! git show refs/remotes/origin/gh-pages:index.html | node "$checker" --sha256 "$1" - >/dev/null; then
  echo 'Pages branch check failed. Fetch origin gh-pages and confirm the Byte lab revision.' >&2
  exit 1
fi
echo "Pages branch verified $1"
if ! curl --fail --silent --show-error --max-time 30 https://anencore94.github.io/streamredact/ |
  node "$checker" --sha256 "$1" - >/dev/null; then
  echo 'Live page check failed. Check connectivity and Pages deployment status, then retry.' >&2
  exit 1
fi
echo "Live page verified $1"
