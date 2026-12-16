#!/bin/sh
# Supplemental sustained checks. Run after replay_256.sh block32 with
# its output directory. Leave all matrix measurements unchanged.
set -eu
d=$(cd "$1" && pwd)
export CARGO_TARGET_DIR="$d/target"
python3 -I benchmarks/redact/compare_256.py "$d" > "$d/long-input.csv"
python3 - "$d/long-input.csv" > "$d/long-cases" <<'PY'
import csv, sys
with open(sys.argv[1]) as f:
    for r in csv.DictReader(f):
        dense = r["chunk"] == "32" and r["load"] == "dense"
        slower = round(float(r["current"]) * 10000) * 100 <= round(float(r["previous"]) * 10000) * 95
        if dense or slower:
            print(r["family"], r["rules"], r["load"], r["chunk"])
PY

for version in previous current; do
    output="$d/long-$version"
    mkdir -p "$output/src"
    cp "$d/current/benchmarks/redact/Cargo.lock" "$output"
    sed "s|path = \"../..\"|path = \"../$version\"|" "$d/current/benchmarks/redact/Cargo.toml" > "$output/Cargo.toml"
    cp "$d/current/benchmarks/redact/src/allocations.rs" "$output/src/"
    sed '/^fn main()/,$d' "$d/current/benchmarks/redact/src/main.rs" > "$output/src/main.rs"
    cat >> "$output/src/main.rs" <<'RS'
fn main() {
    let mut out = Vec::with_capacity(BYTES);
    let mut cases: Vec<_> = include_str!("../../long-cases").lines().collect();
    let label = std::env::args().nth(1).unwrap();
    if label.ends_with('b') {
        cases.reverse();
    }
    for line in cases {
        let parts: Vec<_> = line.split_whitespace().collect();
        let f = Fixture::make(parts[0], parts[1].parse().unwrap(), parts[2]);
        let chunk = parts[3].parse().unwrap();
        let e = Engine::all(&f, true).pop().unwrap().1;
        for _ in 0..3 {
            black_box(ns(&f, &e, chunk, &mut out, 150));
        }
        let times = (0..25).map(|_| format!("{:.2}", ns(&f, &e, chunk, &mut out, 150)))
            .collect::<Vec<_>>().join("|");
        println!("{label},{},{times}", parts.join(","));
    }
}
RS
    cargo build --manifest-path "$output/Cargo.toml" --locked --release --features pcre2 > "$d/long-build.log" 2>&1 || { tail -20 "$d/long-build.log"; exit 1; }
    cp "$CARGO_TARGET_DIR/release/redact-compare" "$output/runner"
done

echo "run,family,rules,load,chunk,round_ns" > "$d/long.csv"
for run in previous-a current-a current-b previous-b; do
    "$d/long-${run%-*}/runner" "$run" >> "$d/long.csv"
done
