#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
node examples/stream-lab/workspace.mjs
manifest=dist/lab/workspace/Cargo.toml
# Cargo splits plain RUSTFLAGS on spaces, including those in checkout paths.
sep=$(printf '\037')
# Resolve relative cache paths before Cargo invokes rustc from a crate directory.
CARGO_HOME=$(node -p 'require("node:path").resolve(process.env.CARGO_HOME || process.env.HOME + "/.cargo")')
export CARGO_HOME
flags="-Ctarget-feature=+simd128"
flags="$flags${sep}--remap-path-prefix=$HOME=/build/home"
flags="$flags${sep}--remap-path-prefix=/var/folders=/build/cache"
flags="$flags${sep}--remap-path-prefix=$PWD=/build/src"
flags="$flags${sep}--remap-path-prefix=$CARGO_HOME=cargo"
CARGO_ENCODED_RUSTFLAGS="$flags" cargo rustc --manifest-path "$manifest" --locked --release --target wasm32-unknown-unknown --features lab --target-dir dist/lab/target -- -C link-arg=--max-memory=67108864
cargo metadata --locked --manifest-path "$manifest" --format-version 1 > dist/lab/metadata.json
node scripts/wasm-notices.mjs dist/lab/metadata.json > dist/lab/NOTICE.txt
node examples/stream-lab/build.mjs
