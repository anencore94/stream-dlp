"""Check complete Linux release runs. Limits apply only to sampled RSS in these fixtures."""
import csv
import json
import sys
from pathlib import Path


def check(rows, duration, count, rss, mib, consistent):
    last_time = -1
    last_count = 0
    peak = 0
    for row in rows:
        now, current, memory = float(row["seconds"]), int(row[count]), int(row[rss])
        if not (last_time < now <= last_time + 90 and current > last_count and consistent(row)):
            raise ValueError(f"inconsistent {count} sample at {now}s")
        if not 0 < memory <= mib * 1024:
            raise ValueError(f"{count} sampled RSS outside 1 KiB to {mib} MiB")
        peak = max(peak, memory)
        last_time, last_count = now, current
    if last_time < duration:
        raise ValueError(f"incomplete {count} run, expected {duration}s")
    return {"seconds": last_time, count: last_count, "peak_sample_kib": peak}


def verify(folder):
    with (folder / "soak.csv").open() as source:
        core = check(csv.DictReader(source), 3600, "fields", "rss_kib", 32,
                     lambda r: int(r["fields"]) % 12 == 0 and int(r["bytes"]) == 16896 * int(r["fields"]))
    with (folder / "slots.csv").open() as source:
        slots = check(csv.DictReader(source), 1800, "cycles", "rss_kib", 128,
                      lambda r: int(r["streams_closed"]) == 7 * int(r["cycles"]))
    with (folder / "gateway-soak.jsonl").open() as source:
        rows = [json.loads(line) for line in source]
    proxy = check(rows, 1800, "waves", "child_rss_kib", 1024,
                  lambda r: r["blocked_provider_bytes"] == 0 and r["blocked"] == 4 * ((r["waves"] + 1) // 2)
                  and r["allowed"] == 4 * (r["waves"] // 2))
    if not rows[-1]["complete"] or rows[-1]["allowed"] != rows[-1]["blocked"] or rows[-1]["allowed_body_bytes"] <= 0:
        raise ValueError("missing final balanced proxy sample")
    return dict(core=core, slots=slots, proxy=proxy)


if __name__ == "__main__":
    print(json.dumps(verify(Path(sys.argv[1])), indent=2))
