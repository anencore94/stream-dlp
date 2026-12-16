#!/bin/sh
# Build both revisions with the same measurement code. Work in ignored
# scratch storage so neither the worktree nor the active WASM file changes.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
cd "$root"
mkdir -p dist
out=$(mktemp -d "$root/dist/embedding.XXXXXXXX")
export GOWORK=off GOTOOLCHAIN=go1.27.4 STREAMREDACT_TEST_BACKEND=wasm
git rev-parse --verify "${BASELINE:-c691fe7}^{commit}" > "$out/baseline"
for side in before after; do
    stage="$out/$side"
    mkdir -p "$stage"
    if [ "$side" = before ]; then
        git archive "$(cat "$out/baseline")" src Cargo.toml Cargo.lock bindings | tar -x -C "$stage"
        export CARGO_TARGET_WASM32_UNKNOWN_UNKNOWN_RUSTFLAGS=""
    else
        git ls-files -z src Cargo.toml Cargo.lock bindings | tar -c --null -T - -f - | tar -xf - -C "$stage"
        export CARGO_TARGET_WASM32_UNKNOWN_UNKNOWN_RUSTFLAGS="-C target-feature=+simd128"
    fi
    mkdir -p "$stage/examples"
    cp examples/load.rs "$stage/examples/"
    mkdir -p "$stage/bindings/go/internal/loadtest"
    cp bindings/go/internal/loadtest/load.go "$stage/bindings/go/internal/loadtest/"
    cp bindings/go/profile_test.go "$stage/bindings/go/"
    # The historical WASM-only revision lacks the optional constructor.
    if [ ! -e "$stage/bindings/go/native_disabled.go" ]; then
        cp bindings/go/native_disabled.go "$stage/bindings/go/"
    fi
    (
        cd "$stage"
        cargo build --release --locked --example load
        cp target/release/examples/load ./load
        cargo rustc --manifest-path bindings/wasm/Cargo.toml --locked --release --target wasm32-unknown-unknown -- -C link-arg=--max-memory=67108864
        cp bindings/wasm/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm scanner.wasm
        cd bindings/go
        go test -mod=readonly -c -o "$stage/go-load" .
    )
done
for side in before after; do
    stage="$out/$side"
    STREAMREDACT_WASM="$stage/scanner.wasm" "$stage/go-load" -test.run '^$' \
        -test.bench '^Benchmark(Families|Scan)$' -test.benchtime 300ms -test.count 3 -test.benchmem > "$out/$side.txt"
done
"${PYTHON:-python3}" benchmarks/embedding.py "$out" > "$out/load.json"
echo "$out"
