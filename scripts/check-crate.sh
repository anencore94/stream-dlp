#!/bin/sh
# Run from the repository root. Checks the source and the independent crate archive.
set -eu
cargo fmt --all -- --check
cargo clippy --locked --release -p stream-dlp --all-targets -- -D warnings
cargo test --locked --release -p stream-dlp
RUSTDOCFLAGS="-D warnings" cargo doc --locked -p stream-dlp --no-deps
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cargo publish --dry-run --locked --registry crates-io -p stream-dlp --target-dir "$stage/target"
cargo package --locked --no-verify -p stream-dlp --target-dir "$stage/target"
for archive in "$stage"/target/package/*.crate; do
    tar -xzf "$archive" -C "$stage"
    package=$(basename "$archive" .crate)
    cargo test --locked --release --manifest-path "$stage/$package/Cargo.toml"
done
