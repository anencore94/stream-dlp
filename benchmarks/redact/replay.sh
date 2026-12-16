#!/bin/sh
# Run from the repository root with the three historical commits available.
set -eu
d=$(mktemp -d)
printf 'Benchmark output in %s\n' "$d"
export CARGO_TARGET_DIR="$d/target"

for pair in initial:9b68eda previous:4b3b404 current:5e30d2b; do
    version=${pair%:*}
    hash=${pair#*:}
    mkdir "$d/$version"
    git archive "$hash" | tar -xf - -C "$d/$version"
    git archive 4b3b404 benchmarks/redact | tar -xf - -C "$d/$version"
    cargo build --release --locked --features pcre2 \
        --manifest-path "$d/$version/benchmarks/redact/Cargo.toml"
    cp "$d/target/release/redact-compare" "$d/$version-bin"
done

"$d/initial-bin" --full --core-only > "$d/baseline-a.csv"
"$d/previous-bin" --full --core-only > "$d/previous-a.csv"
"$d/current-bin" --full > "$d/engines-a.csv"
"$d/current-bin" --full > "$d/engines-b.csv"
"$d/previous-bin" --full --core-only > "$d/previous-b.csv"
"$d/initial-bin" --full --core-only > "$d/baseline-b.csv"

# Check the close clean-literal result in all six orders with warmed runs.
for v in initial previous current; do
    output="$d/focus-$v"
    mkdir -p "$output/src"
    cp "$d/current/benchmarks/redact/Cargo.lock" "$output"
    sed "s|path = \"../..\"|path = \"../$v\"|" "$d/current/benchmarks/redact/Cargo.toml" >"$output/Cargo.toml"
    cp "$d/current/benchmarks/redact/src/allocations.rs" "$output/src/"
    sed '/^fn main()/,$d' "$d/current/benchmarks/redact/src/main.rs" > "$output/src/main.rs"
    cat >> "$output/src/main.rs" <<'END'
fn main() {
    let f = Fixture::make("literal", 64, "clean");
    let e = Engine::all(&f, true).pop().unwrap().1;
    let mut out = Vec::with_capacity(BYTES);
    for _ in 0..40 {
        black_box(ns(&f, &e, 65536, &mut out, 150));
    }
    for _ in 0..25 {
        println!("{:.2}", ns(&f, &e, 65536, &mut out, 150));
    }
}
END
    cargo build --manifest-path "$output/Cargo.toml" --locked --release --features pcre2 > "$d/focus-build" 2>&1 || { tail -12 "$d/focus-build"; exit 1; }
    cp "$CARGO_TARGET_DIR/release/redact-compare" "$output/runner"
done
python3 - "$d" <<'PY'
from pathlib import Path
import csv, itertools, statistics, subprocess, sys

d = Path(sys.argv[1])
cases = ["initial", "previous", "current"]
rates = {v: [] for v in cases}
with (d / "long-clean.csv").open("w") as fp:
    out = csv.writer(fp, lineterminator="\n")
    out.writerow(("order", "position", "version", "gib_s", "field_ns"))
    for i, order in enumerate(itertools.permutations(cases)):
        for j, label in enumerate(order):
            timings = subprocess.check_output(
                [d / f"focus-{label}" / "runner"], text=True
            ).split()
            assert len(timings) == 25
            rate = 1e9 / 4096 / statistics.median(map(float, timings))
            rates[label].append(rate)
            out.writerow([i + 1, j + 1, label, round(rate, 4), "|".join(timings)])
for label, samples in rates.items():
    print(
        label,
        "median",
        statistics.median(samples),
        "range",
        min(samples),
        max(samples),
        [round(x, 2) for x in samples],
    )
PY
python3 -I benchmarks/redact/compare.py "$d" > "$d/changes.csv"
