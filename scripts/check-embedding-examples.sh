#!/bin/sh
# Test the exact examples from the guide with only the staged bundle available.
set -eu
export DLP_DIR="$1"
(cd "$DLP_DIR" && shasum -a 256 -c SHA256SUMS)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
mode=${2:-wasm}
example() {
    awk -v lang="$1" '$0 == "```" lang { found=1; next } found && $0 == "```" { exit } found { print }' "$DLP_DIR/go-$mode.md"
}
example go > main.go
go mod init example.invalid/localagent
sdk=github.com/anencore94/streamredact/bindings/go
go mod edit "-require=$sdk@v0.0.0" "-replace=$sdk=$DLP_DIR/go"
go mod tidy
if [ "$mode" = native ]; then
    test ! -e "$DLP_DIR/streamredact_wasm.wasm"
    CGO_ENABLED=1 go build -tags streamredact_native -o agent .
    # A static Rust archive is required at link time only.
    result=$(./agent)
    test "$result" = 'blocked [0,11)'
    echo "Standalone native Go example blocked [0,11) without a WASM file"
    exit 0
fi
result=$(CGO_ENABLED=0 go run .)
test "$result" = 'blocked [0,11)'
cp "$DLP_DIR/streamredact.mjs" "$DLP_DIR/streamredact_wasm.wasm" .
example js > example.mjs
result=$(node example.mjs)
test "$result" = '{ family: 0, rule: 0, start: 0, end: 11 }'
echo "Bundled Go and Node examples blocked [0,11)"
