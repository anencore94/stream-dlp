"""Compare fixed-width raw and whitespace-normalized matches on synthetic agent output."""

import json
import math
import platform
import random
from collections import Counter
from hashlib import sha256
from importlib.metadata import version
from statistics import median
from time import perf_counter_ns, process_time_ns

from streamredact_adapter.agent import AgentPolicy
from streamredact_native import CodeIndex, Scanner, streamredact_native

SHARED = b"from pathlib import Path\nfrom typing import Iterable, Optional\n"
WIDTHS = (48, 64, 96)


def implementation(i):
    return (
        f"def reserve_{i:03}(units, available, pending):\n"
        f"    reserve = max(pending + {101 + i}, units * {3 + i})\n"
        f"    return min(available - reserve, units + {800 + i})\n"
    ).encode()


def cases():
    # Labels describe what was copied, independently of the detector's threshold.
    for i in range(16):
        code = implementation(i)
        yield "verbatim", True, code
        yield "reformatted", True, code.replace(b"    ", b"\t").replace(b" + ", b"+").replace(b", ", b",")
        yield "partial", True, code.split(b"\n", 1)[1]
        yield "renamed", True, code.replace(b"units", b"count").replace(b"reserve", b"budget")
        yield "unrelated", False, f"def checksum_{i}(s):\n    return sum(ord(c) for c in s) % 256\n".encode()
        yield "shared_imports", False, SHARED + f"ROOT = Path('public/{i}')\n".encode()


def windows(data, width):
    for start in range(len(data) - width + 1):
        yield data[start:start + width]


def evaluate(index, sources, width):
    raw_windows = {w for source in sources for w in windows(source, width)}
    counts = {"raw": Counter(), "normalized": Counter()}
    hits = {}
    for category, protected, data in cases():
        match = index.scan_chunks([data]) is not None
        scan = index.scan()
        for start in range(0, len(data), 7):
            scan.push(data[start:start + 7])
        assert (scan.finish() is not None) == match
        raw = any(w in raw_windows for w in windows(data, width))
        outcomes = hits.setdefault(category, {"protected": protected, "cases": 0, "raw": 0, "normalized": 0})
        outcomes["cases"] += 1
        for name, decision in (("raw", raw), ("normalized", match)):
            outcomes[name] += int(decision)
            counts[name][("true" if decision == protected else "false") + ("_positive" if decision else "_negative")] += 1
    scores = {}
    for name, values in counts.items():
        tp = values["true_positive"]
        scores[name] = {
            "precision": round(tp / (tp + values["false_positive"]), 4),
            "recall": round(tp / (tp + values["false_negative"]), 4),
        }
    return {"scores": scores, "by_category": hits}


def measure(index, size, repeats=100):
    line = b"test src/client.py::test_queue_round_trip PASSED in 0.09s\n"
    data = (line * math.ceil(size / len(line)))[:size]
    parts = [data[i:i + 4096] for i in range(0, size, 4096)]

    def stream():
        scan = index.scan()
        for part in parts:
            scan.push(part)
        return scan.finish() is not None

    scanner = Scanner([r"\bDEMO-[0-9]{6}\b"], [("account", "transfer", 12)])
    basic = AgentPolicy(scanner)
    combined = AgentPolicy(scanner, code_index=index)
    text = data.decode()
    arms = {"streamed_code": stream, "rules": lambda: basic.inspect_tool_result(text),
            "rules_and_code": lambda: combined.inspect_tool_result(text)}
    order = list(arms)
    rng = random.Random(9237)
    timings = {name: [] for name in arms}
    cpu = Counter()
    for trial in range(-5, repeats):
        rng.shuffle(order)
        for name in order:
            cpu_start = process_time_ns()
            start = perf_counter_ns()
            matched = arms[name]()
            elapsed = perf_counter_ns() - start
            used = process_time_ns() - cpu_start
            if matched:
                raise RuntimeError("expected clean test output")
            if trial >= 0:
                timings[name].append(elapsed)
                cpu[name] += used
    row = {"bytes": size, "scans_per_arm": repeats}
    for name, samples in timings.items():
        row[name] = {
            "p50_us": round(median(samples) / 1000, 2),
            "p95_us": round(sorted(samples)[math.ceil(0.95 * repeats) - 1] / 1000, 2),
            "cpu_us_per_scan": round(cpu[name] / repeats / 1000, 2),
            "mib_per_second": round(size * repeats * 1e9 / sum(samples) / 1024**2, 2),
        }
    return row


def main():
    sources = [SHARED + implementation(i) for i in range(256)]
    with open(streamredact_native.__file__, "rb") as binary:
        digest = sha256(binary.read()).hexdigest()
    report = {"platform": platform.platform(), "python": platform.python_version(),
              "version": version("streamredact"), "extension_sha256": digest,
              "source_bytes": sum(map(len, sources)), "files": len(sources), "chunk_bytes": 4096, "results": []}
    for width in WIDTHS:
        index = CodeIndex(sources, width=width)
        report["results"].append({
            "width": width, "index_bytes": index.index_bytes, **evaluate(index, sources, width),
            "clean_output": [measure(index, size) for size in (1024, 65536, 1048576)],
        })
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
