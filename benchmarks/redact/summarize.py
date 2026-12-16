"""Validate the full matrix and pool paired runs without averaging throughputs."""
import csv
import itertools
import math
from pathlib import Path
from statistics import median
import sys


def matrix():
    for family in ("literal", "id", "variable", "mixed", "general"):
        for count, load, chunk in itertools.product(
            (1, 16, 64, 128), ("clean", "sparse", "dense", "near", "log"), (32, 256, 4096, 65536)
        ):
            yield family, count, load, chunk
        for chunk in (1, 8, 1024):
            yield family, 16, "clean", chunk


def read(path):
    records = {}
    with path.open() as f:
        for row in csv.DictReader(f):
            if row["engine"] == "stream-dlp":  # Preserve the original benchmark files.
                row["engine"] = "streamredact"
            key = (row["family"], int(row["rules"]), row["load"], int(row["chunk_bytes"]), row["engine"])
            samples = [float(x) for x in row["round_ns"].split("|")]
            assert len(samples) == int(row["rounds"]) == 9 and int(row["reps"]) > 0
            assert all(math.isfinite(x) and x > 0 for x in samples)
            assert key not in records
            assert abs(median(samples) - float(row["ns_per_field"])) < 0.11
            assert int(row["bytes"]) == 262144
            hits = {"clean": 0, "sparse": 63, "dense": 2047, "near": 0, "log": 255}
            assert int(row["hits"]) == hits[key[2]]
            # The published field median has one more decimal than individual samples.
            elapsed = float(row["ns_per_field"])
            assert abs(262144e9 / (1024**3 * elapsed) - float(row["gib_s"])) < 0.001
            assert abs(elapsed * key[3] / 262144 - float(row["ns_per_chunk"])) < 0.02
            if key[-1] == "streamredact":
                widths = {"literal": 8, "id": 12, "variable": 14, "mixed": 12, "general": 11}
                width = widths[key[0]]
                assert 0 < int(row["first_output_after_bytes"]) <= key[3] + width
                assert 0 <= int(row["retained_bytes"]) <= width + 1
                assert 0 < int(row["state_bytes"]) <= 819
                assert int(row["steady_allocs"]) == 0
                assert 0 <= int(row["push_p50_ns"]) <= int(row["push_p99_ns"])
            records[key] = (row, samples)
    return records


def paired_runs(directory, kind):
    # Older archives contain one pair. If any file from the repeat is
    # present, require both repeat files for every compared build.
    repeat = any((directory / f"{name}-{letter}.csv").exists()
                 for name in ("baseline", "previous", "engines") for letter in "cd")
    letters = "abcd" if repeat else "ab"
    return [read(directory / f"{kind}-{letter}.csv") for letter in letters]


def results(directory):
    for kind in ("baseline", "engines"):
        runs = paired_runs(directory, kind)
        expected = set()
        for case in matrix():
            family, count, load, chunk = case
            engines = ["streamredact"]
            if kind == "engines":
                engines.extend(["regex", "regex-automata", "pcre2-jit"])
                if family == "literal":
                    engines.append("aho-corasick")
                if load in ("clean", "near"):
                    engines.append("copy-only")
            for engine in engines:
                key = (*case, engine)
                expected.add(key)
                records = [r[key] for r in runs]
                ns = median(t for _, times in records for t in times)
                size = int(records[0][0]["bytes"])
                label = engine if kind == "engines" else "initial"
                result = dict(family=family, rules=count, load=load, chunk=chunk, engine=label,
                              gib_s=round(size * 1e9 / (1024**3 * ns), 4),
                              ns_chunk=round(ns * chunk / size, 2))
                if engine == "streamredact":
                    for col in ("first_output_after_bytes", "retained_bytes", "state_bytes",
                                "steady_allocs", "push_p99_ns"):
                        result[col] = max(int(r[col]) for r, _ in records)
                yield result
        assert all(set(run) == expected for run in runs)


if __name__ == "__main__":
    rows = list(results(Path(sys.argv[1])))
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
