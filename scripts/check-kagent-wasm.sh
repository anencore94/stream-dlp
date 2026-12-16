#!/bin/sh
# Compile the actual kagent Go model with an isolated module overlay.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
rev=558e3d761d8ed2b0d23bfef1867a9d1915210121 # kagent v1.0.1
export GOWORK=off GOTOOLCHAIN=go1.27.4
export STREAMREDACT_WASM="${STREAMREDACT_WASM:-$root/bindings/wasm/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm}"
if [ -n "${KAGENT_GO_DIR:-}" ]; then
    source_dir=$KAGENT_GO_DIR
else
    curl --proto '=https' --proto-redir '=https' -fsSL --retry 2 --max-time 150 \
        "https://codeload.github.com/kagent-dev/kagent/tar.gz/$rev" -o "$work/source.tar.gz"
    tar -xzf "$work/source.tar.gz" -C "$work" "kagent-$rev/go"
    source_dir="$work/kagent-$rev/go"
fi
cd "$source_dir"
cp go.mod "$work/probe.mod"
cp go.sum "$work/probe.sum"
sdk=github.com/anencore94/streamredact/bindings/go
go mod edit -modfile="$work/probe.mod" -go=1.27.4 \
    "-require=$sdk@v0.0.0" "-replace=$sdk=$root/bindings/go" \
    "-require=$sdk/kagent@v0.0.0" "-replace=$sdk/kagent=$root/bindings/go/kagent"
if [ "${STREAMREDACT_TEST_BACKEND:-wasm}" = native ]; then
    set -- -tags streamredact_native
else
    set --
fi
go build "$@" -modfile="$work/probe.mod" -mod=mod -o "$work/probe" "$root/integration/optional/kagent_wasm.go"
"$work/probe"
