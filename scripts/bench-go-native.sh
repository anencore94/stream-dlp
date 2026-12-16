#!/bin/sh
# Run identical policy, input, concurrency and tests through one Go binary.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
cd "$root"
mkdir -p dist
out=$(mktemp -d "$root/dist/go-cost.XXXXXXXX")
export GOWORK=off GOTOOLCHAIN=go1.27.4 CGO_ENABLED=1
git describe --always --dirty > "$out/commit"
./scripts/build-go-native.sh
CARGO_TARGET_WASM32_UNKNOWN_UNKNOWN_RUSTFLAGS="-C target-feature=+simd128" cargo rustc \
    --manifest-path bindings/wasm/Cargo.toml --locked --release --target wasm32-unknown-unknown \
    -- -C link-arg=--max-memory=67108864
cp bindings/wasm/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm "$out/scanner.wasm"
(cd bindings/go && go test -tags streamredact_native -mod=readonly -c -o "$out/go-load" .)
for side in wasm native; do
    STREAMREDACT_WASM="$out/scanner.wasm" STREAMREDACT_TEST_BACKEND="$side" "$out/go-load" \
        -test.run '^$' -test.bench '^Benchmark(Families|Scan|Inspect)$' \
        -test.benchtime 300ms -test.count 3 -test.benchmem > "$out/$side.txt"
done
"${PYTHON:-python3}" benchmarks/embedding.py "$out" --go-backends > "$out/load.json"
echo "$out"
