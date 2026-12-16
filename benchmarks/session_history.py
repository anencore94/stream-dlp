"""Compare native turn state against full replay including the standalone field check."""

import json
import platform
import statistics
import time

from streamredact_native import Scanner

POLICY = Scanner([r"\bDEMO-[0-9]{6}\b"], [])


def run(fields, bounded):
    scan = POLICY.turn_scan()
    history = []
    decisions = []
    start = time.perf_counter_ns()
    for part in fields:
        if bounded:
            deny = scan.inspect(part)
        else:
            deny = (POLICY.scan_chunks([part]) is not None
                    or POLICY.scan_chunks([*history, part]) is not None)
            if not deny:
                history.append(part)
        decisions.append(deny)
    elapsed = (time.perf_counter_ns() - start) / 1e6
    if decisions != [False] * (len(fields) - 1) + [True]:
        raise RuntimeError("split final match or clean control failed")
    return elapsed, scan.retained_bytes if bounded else sum(map(len, history))


def measure(count):
    fields = [b"p" * 4096] * (count - 2) + [b" " * (4096 - 8) + b"DEMO-123", b"456 " + b"x" * 4092]
    result = {"turns": count, "bytes_per_turn": 4096}
    for bounded, key in ((False, "replay"), (True, "bounded")):
        run(fields, bounded)
        samples = [run(fields, bounded) for _ in range(7)]
        result[key] = {"median_session_ms": round(statistics.median(t for t, _ in samples), 4),
                       "history_bytes": samples[0][1]}
    return result


if __name__ == "__main__":
    print(json.dumps({"python": platform.python_version(), "platform": platform.platform(),
                      "rows": [measure(n) for n in (8, 64, 256)]}, indent=2))
