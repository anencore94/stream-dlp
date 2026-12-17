#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
manifest=bindings/wasm/Cargo.toml
mkdir -p dist/lab
# Cargo splits plain RUSTFLAGS on spaces, including those in checkout paths.
sep=$(printf '\037')
flags="-Ctarget-feature=+simd128${sep}--remap-path-prefix=$HOME=/build/home${sep}--remap-path-prefix=/var/folders=/build/cache${sep}--remap-path-prefix=$PWD=/build/src"
CARGO_ENCODED_RUSTFLAGS="$flags" cargo rustc --manifest-path "$manifest" --locked --release --target wasm32-unknown-unknown --features lab --target-dir dist/lab/target -- -C link-arg=--max-memory=67108864
cargo metadata --locked --manifest-path "$manifest" --format-version 1 > dist/lab/metadata.json
node scripts/wasm-notices.mjs dist/lab/metadata.json > dist/lab/NOTICE.txt
node examples/stream-lab/build.mjs
