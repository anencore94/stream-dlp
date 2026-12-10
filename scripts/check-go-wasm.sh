#!/bin/sh
# Run from a checkout. Never package or upload deployment policies.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
cd "$root"
export GOWORK=off GOTOOLCHAIN=go1.27.4
export STREAM_DLP_WASM="$root/bindings/wasm/target/wasm32-unknown-unknown/release/stream_dlp_wasm.wasm"
export STREAM_DLP_ORACLE="$root/dist/p2/oracle.json"
mkdir -p dist/p2
manifest=bindings/wasm/Cargo.toml
cargo fmt --manifest-path "$manifest" -- --check
cargo clippy --manifest-path "$manifest" --locked --release --all-targets -- -D warnings
# Enable vectorized byte searches in the module consumed by both hosts.
CARGO_TARGET_WASM32_UNKNOWN_UNKNOWN_RUSTFLAGS="-C target-feature=+simd128" cargo rustc --manifest-path "$manifest" --locked --release --target wasm32-unknown-unknown -- -C link-arg=--max-memory=67108864
cargo run --manifest-path "$manifest" --locked --release --example oracle > "$STREAM_DLP_ORACLE"
node bindings/wasm/test.mjs
unformatted=$(gofmt -l bindings/go integration/optional/kagent_wasm.go)
if [ -n "$unformatted" ]; then
    echo "Run gofmt on $unformatted" >&2
    exit 1
fi
(cd bindings/go && go test -race -mod=readonly -count=1 -v -timeout 240s ./...)
for adapter in bifrost kagent; do
    (cd "bindings/go/$adapter" && CGO_ENABLED=0 go test -mod=readonly -count=1 -v -timeout 240s ./...)
done
./scripts/check-kagent-wasm.sh

# Stage only the files needed by a Go or JS consumer. Use a fresh directory
# so a stale or private file cannot become part of a new build.
out=$(mktemp -d "$root/dist/go-wasm.XXXXXXXX")
cp "$STREAM_DLP_WASM" bindings/wasm/stream-dlp.mjs LICENSE "$out/"
rev=$(git rev-parse HEAD)
sed "s|](\.\./|](https://github.com/anencore94/stream-dlp/blob/$rev/|g" docs/go-wasm.md > "$out/go-wasm.md"
cp bindings/python/licenses/RUST-STANDARD-LIBRARY-COPYRIGHT.html "$out/"
cargo metadata --locked --offline --manifest-path "$manifest" --format-version 1 > dist/p2/metadata.json
node scripts/wasm-notices.mjs dist/p2/metadata.json > "$out/THIRD-PARTY-NOTICES.txt"
for part in . bifrost kagent; do
    mkdir -p "$out/go/$part"
    cp "bindings/go/$part/"*.go "bindings/go/$part/go.mod" "bindings/go/$part/go.sum" "$out/go/$part/"
done
(cd "$out" && shasum -a 256 stream_dlp_wasm.wasm stream-dlp.mjs go/*.go go/go.* go/*/*.go go/*/go.* > SHA256SUMS)
printf '%s\n' "$out" > dist/p2/bundle-path
./scripts/check-embedding-examples.sh "$out"
echo "Verified bundle at $out"
