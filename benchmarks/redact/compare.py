"""Compare the same 415 cases, freezing the original regression cohort."""

from collections import defaultdict
import csv
from itertools import permutations
import math
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from summarize import matrix, read, results


def by_case(directory):
    cases = defaultdict(dict)
    for r in results(directory):
        case = (r["family"], r["rules"], r["load"], r["chunk"])
        if r["engine"] != "copy-only":
            cases[case][r["engine"]] = r
    return cases


def previous_runs(directory):
    runs = [read(directory / f"previous-{letter}.csv") for letter in "ab"]
    expected = {(*case, "stream-dlp") for case in matrix()}
    assert all(set(run) == expected for run in runs)
    for key in sorted(expected):
        samples = runs[0][key][1] + runs[1][key][1]
        yield key[:-1], round(262144e9 / (1024**3 * median(samples)), 4)


def check_focused(path):
    """The six orderings are supplemental evidence, never replacements for matrix rows."""
    with path.open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 18
    versions = ("initial", "previous", "current")
    for i, order in enumerate(permutations(versions)):
        for j, version in enumerate(order):
            row = rows[i * 3 + j]
            assert (int(row["order"]), int(row["position"]), row["version"]) == (
                i + 1,
                j + 1,
                version,
            )
            ns = [float(v) for v in row["field_ns"].split("|")]
            assert len(ns) == 25 and all(math.isfinite(v) and v > 0 for v in ns)
            assert abs(1e9 / (4096 * median(ns)) - float(row["gib_s"])) < 0.0001


def compare(archive, current):
    old = by_case(archive)
    new = by_case(current)
    prev = dict(previous_runs(current))
    assert set(old) == set(new) == set(prev) == set(matrix())
    for case, row in new.items():
        run = row["stream-dlp"]
        hist = old[case]["stream-dlp"]["gib_s"]
        initial = row["initial"]["gib_s"]
        speed = run["gib_s"]
        peers = {
            k: v["gib_s"] for k, v in row.items() if k not in ("initial", "stream-dlp")
        }
        best = max(peers, key=peers.get)
        yield dict(
            family=case[0],
            rules=case[1],
            load=case[2],
            chunk=case[3],
            original_regression=int(hist < old[case]["initial"]["gib_s"]),
            original_initial=old[case]["initial"]["gib_s"],
            original_previous=hist,
            initial=initial,
            previous=prev[case],
            current=speed,
            vs_previous=round(speed / prev[case], 5),
            vs_initial=round(speed / initial, 5),
            best_peer=best,
            best_peer_gib_s=peers[best],
            ns_chunk=run["ns_chunk"],
            push_p99_ns=run["push_p99_ns"],
            state_bytes=run["state_bytes"],
            steady_allocs=run["steady_allocs"],
        )


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1] / "results"
    current = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "redact-followup"
    check_focused(current / "long-clean.csv")
    rows = list(compare(root / "stream-redaction", current))
    assert sum(r["original_regression"] for r in rows) == 53
    output = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    output.writeheader()
    output.writerows(rows)
