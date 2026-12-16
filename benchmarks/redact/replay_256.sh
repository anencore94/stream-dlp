#!/bin/sh
# Run from the repository root with the three revisions available.
set -eu
d=$(mktemp -d)
printf 'Benchmark output in %s\n' "$d"
export CARGO_TARGET_DIR="$d/target"

suite=${1:-dense}
case "$suite" in
    dense) set -- initial:4b3b404 previous:6d10ccd current:22465fc ;;
    small) set -- initial:6d10ccd previous:d98769e current:85d138b ;;
    # The initial build isolates the key layout change.
    block32) set -- initial:1c512b7 previous:c6b57c6 current:cbeb82a ;;
    *) echo "Usage: sh benchmarks/redact/replay_256.sh [dense|small|block32]" >&2; exit 2 ;;
esac

for pair do
    version=${pair%:*}
    hash=${pair#*:}
    mkdir "$d/$version"
    git archive "$hash" | tar -xf - -C "$d/$version"
    for file in Cargo.toml Cargo.lock src/main.rs src/allocations.rs; do
        cmp "$d/initial/benchmarks/redact/$file" "$d/$version/benchmarks/redact/$file"
    done
    cargo build --release --locked --features pcre2 \
        --manifest-path "$d/$version/benchmarks/redact/Cargo.toml"
    cp "$CARGO_TARGET_DIR/release/redact-compare" "$d/$version-bin"
done

measure() {
    bin=$1
    output=$2
    shift 2
    "$d/$bin-bin" --core-only > /dev/null
    "$d/$bin-bin" --full "$@" > "$d/$output.csv"
}

measure initial baseline-a --core-only
measure previous previous-a --core-only
measure current engines-a
measure current engines-b
measure previous previous-b --core-only
measure initial baseline-b --core-only

# Each check is supplemental. Keep all original matrix rows.
focus() {
    for v in initial previous current; do
        output="$d/focus-$5-$v"
        mkdir -p "$output/src"
        cp "$d/current/benchmarks/redact/Cargo.lock" "$output"
        sed "s|path = \"../..\"|path = \"../$v\"|" "$d/current/benchmarks/redact/Cargo.toml" >"$output/Cargo.toml"
        cp "$d/current/benchmarks/redact/src/allocations.rs" "$output/src/"
        sed '/^fn main()/,$d' "$d/current/benchmarks/redact/src/main.rs" > "$output/src/main.rs"
        cat >> "$output/src/main.rs" <<END
fn main() {
    let f = Fixture::make("$1", $2, "$3");
    let e = Engine::all(&f, true).pop().unwrap().1;
    let mut out = Vec::with_capacity(BYTES);
    for _ in 0..40 {
        black_box(ns(&f, &e, $4, &mut out, 150));
    }
    for _ in 0..25 {
        println!("{:.2}", ns(&f, &e, $4, &mut out, 150));
    }
}
END
        cargo build --manifest-path "$output/Cargo.toml" --locked --release --features pcre2 > "$d/focus-build" 2>&1 || { tail -12 "$d/focus-build"; exit 1; }
        cp "$CARGO_TARGET_DIR/release/redact-compare" "$output/runner"
    done
    python3 - "$d" "$5" <<'PY'
from pathlib import Path
import csv, itertools, statistics, subprocess, sys

d = Path(sys.argv[1])
cases = ["initial", "previous", "current"]
rates = {v: [] for v in cases}
with (d / f"{sys.argv[2]}.csv").open("w") as fp:
    out = csv.writer(fp, lineterminator="\n")
    out.writerow(("order", "position", "version", "gib_s", "field_ns"))
    for i, order in enumerate(itertools.permutations(cases)):
        for j, label in enumerate(order):
            timings = subprocess.check_output(
                [d / f"focus-{sys.argv[2]}-{label}" / "runner"], text=True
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
}

focus general 16 clean 1024 general-clean
if [ "$suite" != dense ]; then
    focus literal 16 dense 65536 literal-16
    focus literal 128 dense 65536 literal-128
fi

if [ "$suite" = block32 ]; then
    # Repeat the full matrix in a different order. Keep the first pair.
    measure current engines-c
    measure initial baseline-c --core-only
    measure previous previous-c --core-only
    measure previous previous-d --core-only
    measure initial baseline-d --core-only
    measure current engines-d
fi

python3 -I benchmarks/redact/compare_256.py "$d" > "$d/changes.csv"
python3 -I benchmarks/redact/summarize.py "$d" > "$d/engines.csv"
