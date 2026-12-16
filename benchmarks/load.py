"""Closed-loop benchmark. Run each scenario in a fresh process."""
import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import hashlib
import itertools
import json
import math
import os
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]


def policy(count, width):
    patterns = [rf"\bDEMO{i:03}-[0-9]{{6}}\b" for i in range(count)]
    pairs = [(f"account{i:03}", f"transfer{i:03}", width) for i in range(count)]
    return patterns, pairs


def payload(size, dense):
    unit = b"account000 " + b"x " * 48 + b"transfer000 " + b"x " * 48 if dense else b"ordinary text "
    return (unit * (size // len(unit) + 1))[:size]


def percentile(values, p):
    return values[math.ceil(len(values) * p) - 1]


def exercise(op, concurrency, seconds, proc):
    start_gate = threading.Barrier(concurrency + 1)
    stop = threading.Event()

    def worker():
        samples = deque(maxlen=16384)
        count = 0
        start_gate.wait()
        while not stop.is_set():
            start = time.perf_counter_ns()
            op()
            samples.append(time.perf_counter_ns() - start)
            count += 1
        return count, samples

    def cpu_ns():
        t = proc.cpu_times()
        return round((t.user + t.system) * 1e9)

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        list(pool.map(lambda _: op(), range(concurrency * 4)))
        jobs = [pool.submit(worker) for _ in range(concurrency)]
        idle_rss = peak_rss = proc.memory_info().rss
        cpu_start = cpu_ns()
        start = time.perf_counter()
        start_gate.wait()
        try:
            while (remaining := seconds - (time.perf_counter() - start)) > 0:
                time.sleep(min(0.01, remaining))
                peak_rss = max(peak_rss, proc.memory_info().rss)
        finally:
            stop.set()
        batches = [job.result() for job in jobs]
        end = time.perf_counter()
        cpu = (cpu_ns() - cpu_start) / 1e9
        peak_rss = max(peak_rss, proc.memory_info().rss)
    # RSS excludes the HTTP load generator when the target is a separate proxy.
    values = sorted(itertools.chain.from_iterable(samples for _, samples in batches))
    return summarize(values, sum(count for count, _ in batches), end - start, cpu, idle_rss, peak_rss)


def summarize(values, count, wall, cpu, idle_rss, peak_rss):
    if not values:
        raise RuntimeError("no completed operations")
    return {
        "operations": count, "latency_samples": len(values), "wall_s": wall, "ops_s": count / wall,
        "p50_us": percentile(values, .50) / 1000, "p95_us": percentile(values, .95) / 1000,
        "p99_us": percentile(values, .99) / 1000, "cpu_s": cpu,
        "cpu_cores": cpu / wall, "cpu_us_op": cpu * 1e6 / count,
        "idle_rss_bytes": idle_rss, "sampled_peak_rss_bytes": peak_rss,
    }


def binding(size, rules, gap, dense, concurrency, seconds, reference=False):
    from streamredact_native import Scanner

    scanner = Scanner(*policy(rules, gap), reference=reference)
    text = payload(size, dense)
    chunks = [text[i:i + 1024] for i in range(0, size, 1024)]

    def scan():
        if scanner.scan_chunks(chunks) is not None:
            raise RuntimeError("unexpected match on allow fixture")

    return exercise(scan, concurrency, seconds, psutil.Process())


def run(args):
    sizes, rules, threads = ([1024, 65536, 1048576], [1, 8, 32], [1, 4, 16])
    baseline = (65536, 1, 12, False, 1)
    cases = [("baseline", baseline)]
    cases += [("length", (s, 1, 12, False, 1)) for s in sizes if s != baseline[0]]
    cases += [("rules", (65536, r, 12, False, 1)) for r in rules[1:]]
    cases += [("concurrency", (65536, 1, 12, False, c)) for c in threads[1:]]
    cases += [("dense", (65536, 8, 12, True, 1)), ("gap", (65536, 8, 48, True, 1))]
    if args.quick:
        cases = [case for case in cases if case[1][0] <= 65536 and case[1][-1] <= 4 and case[1][1] <= 8]
    metadata = {"kind": "metadata", "schema": 2, "platform": platform.platform(),
                "machine": platform.machine(), "logical_cpus": os.cpu_count(), "python": sys.version,
                "seconds": args.seconds, "repeats": args.repeat, "expected_groups": len(cases) * len(set(args.modes)), "chunk_bytes": 1024,
                "cargo_lock_sha256": hashlib.sha256((ROOT / "Cargo.lock").read_bytes()).hexdigest()}
    artifacts = {"rust": ROOT / "target/release/examples/load", "pyo3": ROOT / "streamredact_native.abi3.so"}
    metadata["artifact_sha256"] = {}
    for name, artifact in artifacts.items():
        if artifact.is_file():
            with artifact.open("rb") as binary:
                metadata["artifact_sha256"][name] = hashlib.file_digest(binary, "sha256").hexdigest()
    print(json.dumps(metadata), flush=True)
    for name, case in cases:
        size, rules, gap, dense, concurrency = case
        for repeat in range(args.repeat):
            for mode in (args.modes if repeat % 2 == 0 else reversed(args.modes)):
                command = [sys.executable, __file__, "--worker", mode, "--seconds", str(args.seconds),
                           str(size), str(rules), str(gap), str(int(dense)), str(concurrency)]
                proc = subprocess.run(command, stdout=subprocess.PIPE, text=True, check=True, timeout=args.seconds + 90)
                result = json.loads(proc.stdout.strip().splitlines()[-1])
                print(json.dumps({"kind": "sample", "axis": name, "mode": mode, "bytes": size,
                                  "regex_rules": rules, "proximity_rules": rules, "gap": gap,
                                  "dense": dense, "concurrency": concurrency, "repeat": repeat, **result}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=2)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--modes", nargs="+", choices=["rust", "rust-reference", "pyo3", "pyo3-reference", "http-off", "http-on"], default=["rust", "pyo3"])
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--worker")
    parser.add_argument("case", nargs="*", type=int)
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or args.seconds <= 0 or args.repeat <= 0:
        parser.error("positive finite duration and positive repeat count required")
    if len(args.modes) != len(set(args.modes)):
        parser.error("modes must be unique")
    if args.worker:
        size, rules, gap, dense, concurrency = args.case
        if args.worker in ("pyo3", "pyo3-reference"):
            result = binding(size, rules, gap, dense, concurrency, args.seconds, args.worker == "pyo3-reference")
        elif args.worker in ("rust", "rust-reference"):
            from native import native
            result = native(size, rules, gap, dense, concurrency, args.seconds, args.worker == "rust-reference")
        else:
            from proxy import measure_proxy
            result = measure_proxy(args.worker == "http-on", size, rules, gap, dense, concurrency, args.seconds)
        print(json.dumps(result))
    else:
        run(args)
