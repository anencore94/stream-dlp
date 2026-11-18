"""Summarize benchmark repeats and optionally gate against a saved baseline."""
import argparse
import json
import math
from pathlib import Path
from statistics import median

DIMENSIONS = ("mode", "axis", "bytes", "regex_rules", "proximity_rules", "gap", "dense", "concurrency")
METRICS = ("ops_s", "p50_us", "p95_us", "p99_us", "cpu_cores", "cpu_us_op", "sampled_peak_rss_bytes")


def read(path):
    groups = {}
    meta = None
    for line in Path(path).read_text().splitlines():
        row = json.loads(line)
        if row["kind"] == "metadata":
            meta = row
        elif row["kind"] == "sample":
            groups.setdefault(tuple(row[key] for key in DIMENSIONS), []).append(row)
    if not groups or meta is None:
        raise ValueError(f"missing samples or metadata in {path}")
    if len(groups) != meta.get("expected_groups", len(groups)) or any(
        {row["repeat"] for row in rows} != set(range(meta["repeats"])) or len(rows) != meta["repeats"]
        for rows in groups.values()
    ):
        raise ValueError(f"incomplete repeats in {path}")
    return meta, {key: {m: median(row[m] for row in rows) for m in METRICS} for key, rows in groups.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results")
    parser.add_argument("--baseline")
    parser.add_argument("--max-regression-pct", type=float)
    args = parser.parse_args()
    if args.max_regression_pct is not None and (not math.isfinite(args.max_regression_pct) or args.max_regression_pct < 0 or not args.baseline):
        parser.error("a nonnegative gate requires --baseline")
    meta, groups = read(args.results)
    ref = None
    if args.baseline:
        old_meta, ref = read(args.baseline)
        for key in ("schema", "platform", "machine", "logical_cpus", "python", "seconds", "chunk_bytes"):
            if meta[key] != old_meta[key]:
                parser.error(f"baseline differs in {key}")
        if groups.keys() != ref.keys():
            parser.error("baseline scenarios differ")
    failed = False
    for key, values in groups.items():
        mode, axis, size, rules, _, gap, _, concurrency = key
        print(f"{mode:8} {axis:11} {size:7}B rules={rules * 2:2} gap={gap:2} c={concurrency:2} "
              f"{values['ops_s']:9.1f} ops/s  p95={values['p95_us']:9.2f} µs  "
              f"p99={values['p99_us']:9.2f} µs  cpu={values['cpu_cores']:.2f} cores  "
              f"{values['cpu_us_op']:.2f} µs/op  RSS={values['sampled_peak_rss_bytes']/2**20:.2f} MiB")
        if ref is not None:
            for metric in ("ops_s", "p95_us", "p99_us", "cpu_us_op", "sampled_peak_rss_bytes"):
                original = ref[key][metric]
                if original <= 0:
                    continue
                regression = 100 * (values[metric] / original - 1) * (-1 if metric == "ops_s" else 1)
                print(f"  {metric}: {regression:+.1f}% regression")
                if args.max_regression_pct is not None and regression > args.max_regression_pct:
                    failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
