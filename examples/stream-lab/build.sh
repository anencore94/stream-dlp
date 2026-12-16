#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
manifest=bindings/wasm/Cargo.toml
mkdir -p dist/lab
flags="-C target-feature=+simd128 --remap-path-prefix=$HOME=/build/home --remap-path-prefix=$PWD=/build/src --remap-path-prefix=/var/folders=/build/cache"
CARGO_TARGET_WASM32_UNKNOWN_UNKNOWN_RUSTFLAGS="$flags" cargo rustc --manifest-path "$manifest" --locked --release --target wasm32-unknown-unknown --features lab --target-dir dist/lab/target -- -C link-arg=--max-memory=67108864
cargo metadata --locked --manifest-path "$manifest" --format-version 1 > dist/lab/metadata.json
node scripts/wasm-notices.mjs dist/lab/metadata.json > dist/lab/NOTICE.txt
node examples/stream-lab/build.mjs
