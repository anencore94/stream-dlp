#!/bin/sh
# Assemble only known build products and SDK sources. Never ship local policies.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
cd "$root"
case "$1" in
    native) work=dist/native ;;
    wasm) work=dist/p2 ;;
    *) exit 2 ;;
esac
mkdir -p "$work"
out=$(mktemp -d "$root/dist/go-$1.XXXXXXXX")
rev=$(git rev-parse HEAD)
cp LICENSE bindings/python/licenses/RUST-STANDARD-LIBRARY-COPYRIGHT.html "$out/"
for guide in go-wasm go-native; do
    sed "s|](\.\./|](https://github.com/anencore94/stream-dlp/blob/$rev/|g" "docs/$guide.md" > "$out/$guide.md"
done
cargo metadata --locked --offline --manifest-path bindings/wasm/Cargo.toml --format-version 1 > "$work/metadata.json"
node scripts/wasm-notices.mjs "$work/metadata.json" > "$out/THIRD-PARTY-NOTICES.txt"
# Use an allowlist so no local test, credential, cached module or config leaks.
for part in . bifrost kagent; do
    mkdir -p "$out/go/$part"
    cp "bindings/go/$part/go.mod" "bindings/go/$part/go.sum" "$out/go/$part/"
done
for src in engine.go engine_test.go json.go json_borrow.go json_compat.go json_test.go json_borrow_test.go \
    profile_test.go native_disabled.go native_disabled_test.go \
    native_cgo.go native_cgo_test.go bifrost/plugin.go bifrost/plugin_test.go kagent/model.go kagent/model_test.go; do
    cp "bindings/go/$src" "$out/go/$src"
done
if [ "$1" = native ]; then
    mkdir -p "$out/go/lib"
    cp bindings/go/lib/libstream_dlp_go.a "$out/go/lib/"
    cp bindings/go/native_stamp.go "$out/go/"
    printf '%s %s %s\n' "$rev" "$(go env GOOS)" "$(go env GOARCH)" > "$out/BUILD"
    (cd "$out" && shasum -a 256 BUILD go/lib/*.a go/*.go go/go.* go/*/*.go go/*/go.* > SHA256SUMS)
else
    cp "$STREAM_DLP_WASM" bindings/wasm/stream-dlp.mjs "$out/"
    (cd "$out" && shasum -a 256 stream_dlp_wasm.wasm stream-dlp.mjs go/*.go go/go.* go/*/*.go go/*/go.* > SHA256SUMS)
fi
./scripts/check-embedding-examples.sh "$out" "$1"
printf '%s\n' "$out" > "$work/bundle-path"
echo "Verified $1 bundle at $out"
