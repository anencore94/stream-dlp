"""Validate two peer reports. Coverage differences remain visible without ranking products."""

import argparse
import json
import math
from itertools import product
from pathlib import Path

import corpus


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def validate(native, http):
    require(native["smoke"] == http["smoke"], "mixed smoke and full reports")
    smoke = native["smoke"]
    sizes = (1024,) if smoke else (1024, 65536, 1048576)
    require(native["coverage"]["stream"] == http["coverage"]["stream"], "StreamRedact interface drift")
    known = {f"card-{i}-near" for i in range(6)}
    observed = native["coverage"]["stream"]["all"]
    require(observed["fn"] == 0 and set(observed["errors"]) <= known, "new StreamRedact coverage regression")
    require(set(http["fragments"]) == {"stream", "pipelock"}, "missing session engine")
    lines = ["### Synthetic field checks", "", "| Path | Scanner | Hits / 24 | False alarms / 32 |",
             "| --- | --- | ---: | ---: |"]
    for path, report, coverage, custom in (
        ("Rust", native, {"stream", "ark", "siphon"}, {"stream", "regex_set", "siphon"}),
        ("HTTP", http, {"stream", "pipelock"}, {"stream", "pipelock"}),
    ):
        require(report["corpus_sha256"] == corpus.fingerprint(), "different corpus")
        require(set(report["coverage"]) == coverage, "missing coverage engine")
        for name in sorted(coverage):
            row = report["coverage"][name]["all"]
            require(row["tp"] + row["fn"] == 24 and row["tn"] + row["fp"] == 32, "missing examples")
            require(len(row["errors"]) == row["fp"] + row["fn"], "incorrect error list")
            lines.append(f'| {path} | {name} | {row["tp"]} | {row["fp"]} |')
        for rules in (1, 32, 128):
            results = report["custom"][str(rules)]
            require(set(results) == custom, "missing controls")
            for row in results.values():
                require(not row["errors"] and row["fp"] == row["fn"] == 0 and
                        row["tp"] + row["tn"] == len(list(corpus.custom(rules))), "failed custom controls")
        cells = set()
        for row in report["timing"]:
            key = row["engine"], row["rules"], row["bytes"], row["workers"], row.get("workload", "clean")
            require(key not in cells, "duplicate timing")
            cells.add(key)
            require(row["repeats"] == (1 if smoke else 3), "incomplete repeats")
            require(0 < row["p50_us"] <= row["p95_us"] <= row["p99_us"], "invalid percentiles")
            require(math.isfinite(row["ops_s"]) and row["ops_s"] > 0, "invalid throughput")
            require(row.get("scans_per_repeat", row.get("scans", 0)) >= row["workers"], "missing scans")
        if path == "Rust":
            expected = set(product(coverage, ["coverage"], sizes, (1, 8), ["clean"]))
            expected.update(product(custom, (1, 32, 128), sizes, (1, 8), ["clean", "late"]))
            expected.update(product(custom, [32], sizes, (1, 8), ["near"]))
        else:
            expected = set(product(custom, [32], sizes, (1, 8), ["clean"]))
        require(cells == expected, "incomplete timing grid")
    lines += ["", "All shared custom-rule controls passed. Coverage profiles use different policies.", ""]
    for engine, row in sorted(http["fragments"].items()):
        require(row["tp"] + row["fn"] == 14 and row["tn"] + row["fp"] == 14, "missing splits")
        require(not row["errors"] and not row["early_denials"] and row["tp"] == row["tn"] == 14,
                "session control failed")
        lines.append(f"- {engine} passed all 28 session checks without early denials.")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native", type=Path)
    parser.add_argument("http", type=Path)
    args = parser.parse_args()
    print(validate(json.loads(args.native.read_text()), json.loads(args.http.read_text())))
