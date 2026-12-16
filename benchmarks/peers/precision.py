"""Compare opt-in agent policies against the original labeled controls and generic matcher."""
import argparse
import gc
import json
import random
import statistics
import subprocess
import sys
import time
import tracemalloc
from importlib.metadata import version
from pathlib import Path

import corpus
import run
from streamredact_adapter.sessions import SessionGuard, SignalPolicy
from streamredact_native import CodeIndex, RenameIndex, Scanner

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import code_excerpts as code


def coverage():
    cases = list(corpus.coverage())
    scores = {}
    for name, check in (("shapes", []), ("luhn", [2])):
        scanner = Scanner(corpus.COVERAGE, [], luhn=check)
        verdicts = []
        for case in cases:
            raw = case.text.encode()
            whole = scanner.scan_chunks([raw])
            scan = scanner.scan()
            for b in raw:
                scan.push(bytes([b]))
            if scan.finish() != whole:
                raise RuntimeError("checksum split drift")
            verdicts.append(whole is not None)
        scores[name] = run.score(cases, verdicts)
    if scores["luhn"]["errors"] or scores["shapes"]["fp"] != 6:
        raise RuntimeError("checksum controls changed")
    return scores


def timed(arms, repeats):
    samples = {name: [] for name in arms}
    rng = random.Random(17)
    order = list(arms)
    for i in range(-5, repeats):
        rng.shuffle(order)
        for name in order:
            start = time.perf_counter_ns()
            hit = arms[name]()
            elapsed = time.perf_counter_ns() - start
            if hit:
                raise RuntimeError("unexpected denial of a clean log")
            if i >= 0:
                samples[name].append(elapsed)
    return {name: round(statistics.median(times) / 1000, 3) for name, times in samples.items()}


def excerpts(smoke):
    files = [code.SHARED + code.implementation(i) for i in range(256)]
    exact = CodeIndex(files, width=64)
    renames = RenameIndex(files, tokens=24)
    rows = {}
    for category, protected, data in code.cases():
        row = rows.setdefault(category, {"protected": protected, "cases": 0, "exact": 0, "combined": 0})
        row["cases"] += 1
        hit = exact.scan_chunks([data]) is not None
        renamed = renames.scan_chunks([data])
        if renamed != renames.scan_chunks([data[i:i+7] for i in range(0, len(data), 7)]):
            raise RuntimeError("rename split drift")
        row["exact"] += hit
        row["combined"] += hit or renamed is not None
    if any(row["combined"] != row["cases"] * row["protected"] for row in rows.values()):
        raise RuntimeError("source coverage changed")
    chunks = [(b"test src/client.py::test_queue_round_trip PASSED in 0.09s\n" * 1200)[:65536]]
    repeats = 3 if smoke else 100
    cost = timed({"exact": lambda: exact.scan_chunks(chunks),
                  "combined": lambda: exact.scan_chunks(chunks) or renames.scan_chunks(chunks)}, repeats)
    return {"by_category": rows, "clean_64k_p50_us": cost, "repeats": repeats}


def sessions():
    signals = ["postal=", "birth=", "role="]
    scanner = Scanner([], [])
    old = SessionGuard(scanner, signals=signals, threshold=2)
    new = SessionGuard(scanner, signal_policy=SignalPolicy(signals, groups=[[0, 1]], window=3))
    cases = [
        (["postal=A", "birth=2000"], True),
        (["birth=2000", "public", "postal=B"], True),
        (["postal=A", "public", "postal=B", "public", "birth=2000"], True),
        (["postal=A", "public", "public", "birth=2000"], False),
        (["postal=A", "role=QA"], False),
        (["birth=2000", "role=QA"], False),
        (["postal=A", "postal=B"], False),
        (["public", "public"], False),
    ]
    labels = [corpus.Case(f"session-{i}", "turns", "", deny) for i, (_, deny) in enumerate(cases)]
    results = {}
    for name, guard in (("any_two", old), ("group_window", new)):
        verdicts = []
        for i, (fields, _) in enumerate(cases):
            observed = [guard.inspect("test", str(i), j, text.encode()) for j, text in enumerate(fields)]
            if any(observed[:-1]):
                raise RuntimeError("early denial")
            verdicts.append(observed[-1])
        results[name] = run.score(labels, verdicts)
    if results["group_window"]["errors"] or results["any_two"]["fp"] != 3:
        raise RuntimeError("session controls changed")
    return results


def session_memory(smoke):
    # Trace only Python objects retained by already compiled policies. The
    # native suffix and allocator overhead are outside this measurement.
    scanner = Scanner([r"\bDEMO-[0-9]{6}\b"], [])
    policy = SignalPolicy(["postal=", "birth=", "role="], groups=[[0, 1]], window=3)
    count = 16 if smoke else 1024
    keys = [str(i) for i in range(count)]
    result = {"sessions": count}
    for name, signals in (("no_signals", None), ("group_window", policy)):
        guard = SessionGuard(scanner, capacity=count, signal_policy=signals)
        gc.collect()
        tracemalloc.start()
        try:
            baseline = tracemalloc.get_traced_memory()[0]
            snapshots = {}
            for turn in range(4 if smoke else 32):
                text = b"postal=A" if turn % 3 == 0 else b"public tool result"
                for key in keys:
                    if guard.inspect("test", key, turn, text):
                        raise RuntimeError("unexpected session denial")
                if turn in (0, 3, 31):
                    snapshots[str(turn + 1)] = round((tracemalloc.get_traced_memory()[0] - baseline) / count, 2)
            result[name] = snapshots
        finally:
            tracemalloc.stop()
    return result


def benchmark(smoke):
    rows = []
    for rules in (32, 128):
        patterns = corpus.custom_rules(rules)
        # A noncapturing wrapper preserves regex semantics and bypasses the
        # restricted layout parser. Both arms use the same compiled binary.
        variants = {"generic": [f"(?:{p})" for p in patterns], "specialized": patterns}
        for name, sources in variants.items():
            cases = list(corpus.custom(rules))
            result = run.native("stream", rules, patterns=sources, cases=[c.text for c in cases])
            if run.score(cases, result)["errors"]:
                raise RuntimeError(f"{name} failed shared controls")
        for size in ([1024] if smoke else [1024, 65536, 1048576]):
            for workers in (1, 8):
                for workload in ("clean", "near", "late"):
                    text = corpus.payload(size, rules, workload == "late", dense=workload == "near")
                    count = 16 if smoke else {1024: 8192, 65536: 512, 1048576: 128}[size]
                    results = {k: [] for k in variants}
                    repeats = 1 if smoke else 5
                    for rep in range(repeats):
                        for name in list(variants)[::1 if rep % 2 == 0 else -1]:
                            row = run.native("stream", rules, patterns=variants[name], text=text, workers=workers,
                                             rounds=count // workers, expected=workload == "late")
                            if row["scans"] != count:
                                raise RuntimeError("incomplete timing trial")
                            results[name].append(row)
                    rows.append({"rules": rules, "bytes": size, "workers": workers, "workload": workload,
                                 "repeats": repeats, "scans_per_repeat": count,
                                 **{name: run.summary(trials) for name, trials in results.items()}})
    return rows


def main(smoke):
    result = {**run.metadata(), "smoke": smoke, "binding": version("streamredact"),
              "rustc": subprocess.check_output(["rustc", "-V"], text=True).strip(),
              "core": run.native_versions()["stream"],
              "coverage": coverage(), "excerpts": excerpts(smoke), "sessions": sessions(),
              "python_bytes_per_session": session_memory(smoke), "timing": benchmark(smoke)}
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true")
    main(parser.parse_args().smoke)
