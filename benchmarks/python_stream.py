"""Compare Python push-per-chunk with a single batched scan of identical bytes."""

import argparse
import gc
import hashlib
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
import platform
import statistics
import sys
import time
import zipfile

from streamredact_native import Scanner, streamredact_native

PATTERNS = [r"\bDEMO-[0-9]{6}\b"]
PROXIMITY = [("account", "transfer", 12)]
DEFAULT_WIDTHS = (1, 8, 64, 256, 1024, 4096, 16384)
MODES = ("batch", "push")


def partition(text, width):
    return [text[start:start + width] for start in range(0, len(text), width)]


def scan_incrementally(scanner, chunks):
    session = scanner.scan()
    for chunk in chunks:
        if (hit := session.push(chunk)) is not None:
            return hit
    return session.finish()


def assert_parity(scanner, chunks, expected):
    batch = scanner.scan_chunks(chunks)
    push = scan_incrementally(scanner, chunks)
    if batch != expected or push != expected:
        raise RuntimeError(f"unexpected result for {len(chunks)} chunks: {batch=}, {push=}, {expected=}")


def timed(operation, iterations):
    started = time.perf_counter_ns()
    for _ in range(iterations):
        operation()
    return time.perf_counter_ns() - started


def stats(values):
    ordered = sorted(values)
    return {
        "median": statistics.median(ordered),
        "p95": ordered[math.ceil(len(ordered) * 0.95) - 1],
        "min": ordered[0],
        "max": ordered[-1],
    }


def benchmark(scanner, payload, width, rounds, target_ns, start_mode):
    chunks = partition(payload, width)
    assert_parity(scanner, chunks, None)
    # A separate positive case verifies a match that spans small chunks.
    assert_parity(scanner, partition(b"demo-123456!", width), (0, 0, 11))

    operations = {
        "batch": lambda: scanner.scan_chunks(chunks),
        "push": lambda: scan_incrementally(scanner, chunks),
    }
    pilot = max(timed(operation, 3) / 3 for operation in operations.values())
    iterations = max(1, min(20000, round(target_ns / pilot)))
    pairs = []
    for index in range(-4, rounds):
        first = MODES[(start_mode + index) % 2]
        second = MODES[1 - MODES.index(first)]
        elapsed = {mode: timed(operations[mode], iterations) for mode in (first, second)}
        if index >= 0:
            pairs.append({"first": first, **elapsed})

    summaries = {mode: stats([pair[mode] / iterations for pair in pairs]) for mode in MODES}
    summaries["push_minus_batch_per_chunk"] = stats([
        (pair["push"] - pair["batch"]) / iterations / len(chunks) for pair in pairs
    ])
    return {
        "chunk_bytes": width,
        "chunks_per_field": len(chunks),
        "iterations_per_arm_per_round": iterations,
        "per_round_mean_ns_per_field": {mode: summaries[mode] for mode in MODES},
        "per_round_mean_ns_per_chunk_paired_delta": summaries["push_minus_batch_per_chunk"],
        "raw_pairs_total_ns": pairs,
    }


def benchmark_empty_push(scanner, rounds, target_ns):
    def measure_pair(chunks, push_first):
        session = scanner.scan()
        push = session.push

        def push_loop():
            for chunk in chunks:
                push(chunk)

        def pass_loop():
            for chunk in chunks:
                pass

        order = ("push_empty", "python_pass") if push_first else ("python_pass", "push_empty")
        loops = {"push_empty": push_loop, "python_pass": pass_loop}
        elapsed = {mode: timed(loops[mode], 1) for mode in order}
        if session.finish() is not None:
            raise RuntimeError("empty scan produced a match")
        return {"first": order[0], **elapsed}

    pilot_count = 4096
    pilot = measure_pair((b"",) * pilot_count, False)["push_empty"] / pilot_count
    calls = max(1, min(2000000, round(target_ns / pilot)))
    chunks = (b"",) * calls
    pairs = []
    for index in range(-4, rounds):
        pair = measure_pair(chunks, bool(index % 2))
        if index >= 0:
            pairs.append(pair)
    return {
        "calls_per_round": calls,
        "per_round_mean_ns_per_iteration": {
            mode: stats([pair[mode] / calls for pair in pairs])
            for mode in ("python_pass", "push_empty")
        },
        "per_round_mean_ns_per_call_paired_delta": stats([
            (pair["push_empty"] - pair["python_pass"]) / calls for pair in pairs
        ]),
        "raw_pairs_total_ns": pairs,
    }


def measured_artifact(wheel):
    extension = Path(streamredact_native.__file__).resolve()
    if not extension.is_relative_to(Path(sys.prefix).resolve()):
        raise RuntimeError("install the wheel in the active environment before benchmarking")
    binary = extension.read_bytes()
    metadata = {"python_package_version": version("streamredact"),
                "extension_sha256": hashlib.sha256(binary).hexdigest()}
    if wheel is not None:
        with zipfile.ZipFile(wheel) as archive:
            member, = (name for name in archive.namelist() if name.endswith("/" + extension.name))
            if archive.read(member) != binary:
                raise RuntimeError("supplied wheel and imported extension differ")
        metadata.update(wheel_name=wheel.name, wheel_sha256=hashlib.sha256(wheel.read_bytes()).hexdigest())
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=65536)
    parser.add_argument("--widths", nargs="+", type=int)
    parser.add_argument("--rounds", type=int, default=30)
    parser.add_argument("--sample-ms", type=float, default=20)
    parser.add_argument("--wheel", type=Path)
    args = parser.parse_args()
    if args.size <= 0 or args.rounds <= 0 or not math.isfinite(args.sample_ms) or args.sample_ms <= 0:
        parser.error("size, rounds and sample-ms must be positive")
    widths = args.widths
    if widths is None:
        widths = sorted({width for width in DEFAULT_WIDTHS if width <= args.size} | {args.size})
    if any(width <= 0 or width > args.size for width in widths) or len(set(widths)) != len(widths):
        parser.error("chunk widths must be unique and between 1 and size")

    artifact = measured_artifact(args.wheel)
    unit = b"The policy accepts this ordinary and synthetic field. "
    payload = (unit * (args.size // len(unit) + 1))[:args.size]
    scanner = Scanner(PATTERNS, PROXIMITY)
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        cases = [
            benchmark(scanner, payload, width, args.rounds, args.sample_ms * 1e6, index % 2)
            for index, width in enumerate(widths)
        ]
        empty_push = benchmark_empty_push(scanner, args.rounds, args.sample_ms * 1e6)
    finally:
        if was_enabled:
            gc.enable()
    print(json.dumps({
        "schema_version": 1,
        "artifact": artifact,
        "python": sys.version,
        "platform": platform.platform(),
        "logical_cpus": os.cpu_count(),
        "cpu": platform.processor(),
        "perf_counter_resolution_ns": time.get_clock_info("perf_counter").resolution * 1e9,
        "payload_bytes": len(payload),
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "expected_hit": None,
        "regex_patterns": PATTERNS,
        "proximity_rules": PROXIMITY,
        "rounds": args.rounds,
        "target_ms_per_arm_per_round": args.sample_ms,
        "warmup_rounds": 4,
        "gc_during_measurement": False,
        "cases": cases,
        "empty_push_calibration": empty_push,
    }, indent=2))


if __name__ == "__main__":
    main()
