#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
: "${LAB_PYTHON:?Set LAB_PYTHON to an interpreter with StreamRedact installed}"
sh examples/stream-lab/build.sh
export STREAMREDACT_WASM="$PWD/dist/lab/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm"
export STREAMREDACT_ORACLE="$PWD/dist/lab/oracle.json"
cargo run --manifest-path bindings/wasm/Cargo.toml --locked --release --example oracle > "$STREAMREDACT_ORACLE"
node bindings/wasm/test.mjs
node examples/stream-lab/trace.test.mjs
node examples/stream-lab/check.mjs
mkdir -p dist/verified-lab
cp dist/stream-lab.html dist/verified-lab/index.html
(cd dist/verified-lab && shasum -a 256 index.html > SHA256SUMS)
node --test examples/stream-lab/download.test.mjs
node examples/stream-lab/verify-download.mjs dist/verified-lab/SHA256SUMS dist/stream-lab.html
