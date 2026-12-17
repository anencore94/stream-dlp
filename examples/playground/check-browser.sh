#!/bin/sh
# Run from the checkout root after building the standalone playground.
set -eu
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cp examples/stream-lab/package.json examples/stream-lab/package-lock.json examples/playground/check.mjs "$stage/"
npm ci --prefix "$stage" --ignore-scripts --no-audit --no-fund
node "$stage/check.mjs" "${1:-dist/streamredact.html}"
