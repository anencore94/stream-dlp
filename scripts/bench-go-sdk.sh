#!/bin/sh
# One binary per SDK with identical validation, policy and data on both paths.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
cd "$root"
mkdir -p dist
out=$(mktemp -d "$root/dist/sdk-cost.XXXXXXXX")
export GOWORK=off GOTOOLCHAIN=go1.27.4 CGO_ENABLED=1
git describe --always --dirty > "$out/commit"
./scripts/build-go-native.sh
CARGO_TARGET_WASM32_UNKNOWN_UNKNOWN_RUSTFLAGS="-C target-feature=+simd128" cargo rustc \
    --manifest-path bindings/wasm/Cargo.toml --locked --release --target wasm32-unknown-unknown \
    -- -C link-arg=--max-memory=67108864
export STREAMREDACT_WASM="$out/scanner.wasm"
cp bindings/wasm/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm "$STREAMREDACT_WASM"
for adapter in bifrost kagent; do
    (cd "bindings/go/$adapter" && go test -mod=readonly -tags streamredact_native -c -o "$out/$adapter" .)
    for backend in native wasm; do
        STREAMREDACT_TEST_BACKEND="$backend" "$out/$adapter" -test.run '^Test(DirectFields|SerializedFallback)$' \
            -test.bench '^BenchmarkSDK$' -test.benchtime=200ms -test.benchmem -test.count=3 > "$out/$adapter-$backend.txt" ||
            { tail -20 "$out/$adapter-$backend.txt"; exit 1; }
    done
done
"${PYTHON:-python3}" benchmarks/go_sdk.py "$out" > "$out/load.json"
echo "$out"
