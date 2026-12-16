#!/bin/sh
# Vary only the Go JSON reader. Use the same engine, policy, prebuilt
# documents, Rust archive, WASM module and Go benchmark code on both sides.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
cd "$root"
mkdir -p dist
out=$(mktemp -d "$root/dist/go-json.XXXXXXXX")
export GOWORK=off GOTOOLCHAIN=go1.27.4 CGO_ENABLED=1
git rev-parse --verify '0418687ff496a3eb7af087655a2149e65a10ad7d^{commit}' > "$out/baseline"
git describe --always --dirty > "$out/commit"
./scripts/build-go-native.sh
CARGO_TARGET_WASM32_UNKNOWN_UNKNOWN_RUSTFLAGS="-C target-feature=+simd128" cargo rustc \
    --manifest-path bindings/wasm/Cargo.toml --locked --release --target wasm32-unknown-unknown \
    -- -C link-arg=--max-memory=67108864
export STREAMREDACT_WASM="$out/scanner.wasm"
cp bindings/wasm/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm "$STREAMREDACT_WASM"
mkdir -p "$out/base/internal/loadtest"
cp bindings/go/internal/loadtest/load.go "$out/base/internal/loadtest/"
mkdir -p "$out/base/lib" "$out/base/internal/inspect"
cp bindings/go/internal/inspect/*.go "$out/base/internal/inspect/"
git show "$(cat "$out/baseline"):bindings/go/json.go" > "$out/base/json.go"
for file in go.mod go.sum engine.go engine_test.go profile_test.go native_cgo.go native_stamp.go native_disabled.go lib/libstreamredact_go.a; do
    cp "bindings/go/$file" "$out/base/$file"
done
(cd "$out/base" && go test -tags streamredact_native -mod=readonly -c -o "$out/before" .)
(cd bindings/go && go test -tags streamredact_native -mod=readonly -c -o "$out/after" .)
(cd bindings/go && go test -mod=readonly -list '^TestJSONBorrowedStorage$' ./internal/inspect) | grep -qx TestJSONBorrowedStorage
for pair in 'before after' 'after before' 'before after'; do
    for backend in native wasm; do
        for side in $pair; do
            STREAMREDACT_TEST_BACKEND="$backend" "$out/$side" -test.run '^$' -test.bench '^BenchmarkInspect$' \
                -test.benchtime 300ms -test.benchmem >> "$out/$backend-$side.txt"
        done
    done
done
"${PYTHON:-python3}" benchmarks/go_json.py "$out" > "$out/load.json"
echo "$out"
