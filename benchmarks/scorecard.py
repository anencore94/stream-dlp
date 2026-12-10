"""Regenerate the measured tables in SCORECARD.md from saved benchmark fixtures."""
import argparse
import json
import sys
from collections import defaultdict
from math import ceil
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import compare

DATA = HERE / "results"
CARD = HERE / "SCORECARD.md"
JSON_CARD = HERE / "go-json.md"
SDK_CARD = HERE / "go-sdk.md"
MIB = 1024**2


def table(headers, rows):
    return "\n".join(
        "| " + " | ".join(map(str, row)) + " |"
        for row in (headers, ["---"] * len(headers), *rows)
    )


def hook_rows():
    return [json.loads(line) for line in (DATA / "hook-rule-count.jsonl").read_bytes().splitlines()]


def hooks(rows):
    meta, *records = rows
    cases = {f"rules-{n}": [65536, n // 2, 12, False] for n in (2, 4, 8, 16, 32, 64)}
    if meta["cases"] != cases or meta["rounds"] != 100:
        raise ValueError("hook workload changed")
    samples = defaultdict(dict)
    for row in records:
        if row["kind"] != "sample":
            continue
        key = row["case"], row["arm"]
        if row["round"] in samples[key]:
            raise ValueError(f"duplicate round in {key}")
        samples[key][row["round"]] = row["hook_wall_ns"]
    result = []
    for name, (_, pairs, _, _) in cases.items():
        ref, opt, noop = [samples[name, arm] for arm in ("reference", "optimized", "noop")]
        if any(arm.keys() != set(range(meta["rounds"])) for arm in (ref, opt, noop)):
            raise ValueError(f"incomplete rounds for {name}")
        raw = sorted(opt.values())
        deltas = [median(a[i] - b[i] for i in a) / 1000 for a, b in ((ref, noop), (opt, noop), (ref, opt))]
        result.append([pairs * 2, *(f"{d:.2f}" for d in deltas), f"{raw[94]/1000:.2f}",
                       f"{raw[98]/1000:.2f}", f"{sum(opt[i] < ref[i] for i in ref)}/100"])
    return table(["Rules", "Per-rule p50", "Combined p50", "Saved p50", "p95", "p99", "Wins"], result)


def load():
    meta, groups = compare.read(DATA / "load-ab.jsonl")
    if (meta["seconds"], meta["repeats"], meta["chunk_bytes"]) != (1, 3, 1024):
        raise ValueError("load workload changed")
    rows = []
    for axis, kib, pairs, clients in (
        ("length", 1, 1, 1), ("baseline", 64, 1, 1), ("length", 1024, 1, 1),
        ("rules", 64, 32, 1), ("concurrency", 64, 1, 4), ("concurrency", 64, 1, 16),
    ):
        for mode in ("rust", "pyo3"):
            m = groups[mode, axis, kib * 1024, pairs, pairs, 12, False, clients]
            rows.append([mode, kib, pairs * 2, clients, f"{m['ops_s']:,.0f}",
                         *(f"{m[k]:.2f}" for k in ("p50_us", "p95_us", "p99_us", "cpu_us_op")),
                         f"{m['sampled_peak_rss_bytes']/MIB:.2f}"])
    return table(["API", "KiB", "Rules", "Clients", "Ops/s", "p50", "p95", "p99", "CPU", "RSS MiB"], rows)


def code(report):
    index, = [item for item in report["results"] if item["width"] == 64]
    rows = []
    for case in index["clean_output"]:
        basic, combined = case["rules"], case["rules_and_code"]
        rows.append([case["bytes"] // 1024, f"{basic['p50_us']:.2f}", f"{combined['p50_us']:.2f}",
                     f"{combined['p95_us']:.2f}", f"{combined['cpu_us_per_scan']:.2f}",
                     f"{combined['mib_per_second']:.2f}"])
    costs = table(["KiB", "Rules p50", "+ Code p50", "+ Code p95", "+ Code CPU", "+ Code MiB/s"], rows)
    scores = index["scores"]["normalized"]
    return (f"{costs}\n\nThe {report['files']} references occupied {report['source_bytes']:,} bytes. "
            f"The index used {index['index_bytes']:,} heap bytes. At width 64 the normalized matcher "
            f"had {scores['precision']:.0%} precision and {scores['recall']:.0%} recall.")


def uploads(latency, memory):
    if any(latency[key] != memory[key] for key in (
        "system", "python", "litellm", "checkout_commit", "extension_sha256", "middleware_sha256"
    )) or not (latency["payload_bytes"] == memory["body_bytes"] == MIB
               and latency["client_chunk_bytes"] == memory["chunk_bytes"] == 16384):
        raise ValueError("different HTTP and RSS workloads")
    waves = defaultdict(list)
    for run in latency["runs"]:
        n = run["clients"]
        for wave in run["waves"]:
            if (len(wave["request_ns"]) != n or wave["provider_connections"] != n
                    or wave["provider_body_bytes"] != n * latency["provider_body_bytes_per_allow"]):
                raise ValueError("incomplete HTTP delivery")
            waves[n, wave["mode"]].append(wave)
    trials = {(row["clients"], row["threshold_bytes"]): row["trials"] for row in memory["cases"]}
    rows = []
    for n in (1, 8):
        for mode in ("baseline", "spool-64k", "spool-1024k"):
            group = waves[n, mode]
            samples = sorted(ns / 1e6 for w in group for ns in w["request_ns"])
            runs = trials[n, latency["threshold_bytes"].get(mode)]
            if len(samples) != 128 or len(runs) != 3:
                raise ValueError("incomplete upload samples")
            rate = len(samples) * 1e9 / sum(w["wave_ns"] for w in group)
            pause = median(r["before_last_chunk"]["rss_bytes"] - r["idle"]["rss_bytes"] for r in runs)
            peak = median(r["sampled_peak_rss_bytes"] - r["idle"]["rss_bytes"] for r in runs)
            rows.append([n, mode, f"{median(samples):.2f}", f"{samples[ceil(len(samples)*.95)-1]:.2f}",
                         f"{rate:.1f}", f"{pause/MIB:.2f}", f"{peak/MIB:.2f}"])
    return table(["Clients", "Path", "p50 ms", "p95 ms", "Active req/s", "Paused MiB", "Peak MiB"], rows)


def gateway(report):
    rows = []
    deliveries = total_bytes = 0
    if [(case["body_bytes"], case["clients"]) for case in report["cases"]] != [
        (size, n) for size in (4096, 65536) for n in (1, 8)
    ] or report["requests_per_arm"] != 256:
        raise ValueError("sidecar workload changed")
    for case in report["cases"]:
        size, n = case["body_bytes"], case["clients"]
        if case["denied_status"] != 400 or case["denied_mock_bytes"] or case["denied_mock_requests"]:
            raise ValueError("sidecar denial did not prevent delivery")
        for arm in ("direct", "guarded"):
            waves = case["waves"][arm]
            samples = sorted(ns / 1e6 for wave in waves for ns in wave["latency_ns"])
            if len(samples) != 256 or any(len(w["latency_ns"]) != n for w in waves):
                raise ValueError("incomplete sidecar timings")
            allowed = len(samples) + n * report["warmup_waves"]
            deliveries += allowed
            total_bytes += allowed * size
            rate = 1e9 * len(samples) / sum(w["duration_ns"] for w in waves)
            cpu = case["sidecar_cpu_us_per_request"]
            rss = case["sidecar_max_post_wave_rss_bytes"] / MIB
            rows.append([size // 1024, n, arm, f"{median(samples):.3f}",
                         *(f"{samples[ceil(p*len(samples))-1]:.3f}" for p in (.95, .99)), f"{rate:,.0f}",
                         f"{cpu:.0f}" if arm == "guarded" else "—", f"{rss:.2f}" if arm == "guarded" else "—"])
    if deliveries != report["mock_requests_including_warmup"] or total_bytes != report["mock_bytes_including_warmup"]:
        raise ValueError("unexpected delivery totals")
    return table(["KiB", "Clients", "Path", "p50 ms", "p95 ms", "p99 ms", "Req/s", "CPU µs/req", "RSS MiB"], rows)


def go_inspect_samples(lines):
    samples = defaultdict(list)
    for line in lines:
        if line.startswith("BenchmarkInspect/"):
            parts = line.split()
            _, case, size = parts[0].split("/")
            if parts[3::2] != ["ns/op", "MB/s", "B/op", "allocs/op"]:
                raise ValueError("unexpected Go benchmark units")
            samples[case, int(size.split("B-")[0])].append((float(parts[2]), int(parts[6])))
    expected = {(case, n) for case in ("allow", "deny", "escaped") for n in (1024, 65536, MIB)}
    if set(samples) != expected or any(len(group) != 3 for group in samples.values()):
        raise ValueError("incomplete Go inspection timings")
    return {key: tuple(map(median, zip(*group))) for key, group in samples.items()}


def go_inspect():
    rows = []
    for host in ("native", "wasm"):
        before, after = [go_inspect_samples((DATA / "go-json" / f"{host}-{side}.txt").read_text().splitlines())
                         for side in ("before", "after")]
        for n, size in [(1024, "1 KiB"), (65536, "64 KiB"), (MIB, "1 MiB")]:
            for case, label in [("allow", "allowed"), ("deny", "late denial"), ("escaped", "escaped")]:
                old, old_bytes = before[case, n]
                new, new_bytes = after[case, n]
                rows.append([host, f"{size} {label}", f"{old/1e6:.5f}", f"{new/1e6:.5f}",
                             f"{old/new:.2f}×", f"{old_bytes:,}", f"{new_bytes:,}"])
    return table(["Backend", "Tool result", "Before ms", "After ms", "Speedup", "Go bytes before", "Go bytes after"], rows)


def go_json_load(report):
    keys = [(host, workers, side) for host in ("native", "wasm") for workers in (1, 4) for side in ("before", "after")]
    samples = {(r["backend"], r["workers"], r["version"]): r for r in report["measurements"]}
    if (report["tool_result_bytes"] != MIB or report["seconds"] != 3 or set(samples) != set(keys)
            or len(report["measurements"]) != len(keys)):
        raise ValueError("incomplete or changed Chat load matrix")
    rows = []
    for key in keys:
        m = samples[key]
        if not 0 < m["latency_samples"] <= m["operations"]:
            raise ValueError("missing Chat latency samples")
        rows.append([*key, f"{m['ops_s']:,.0f}",
                     *(f"{m[k]/1000:.3f}" for k in ("p50_us", "p95_us", "p99_us", "cpu_us_op")),
                     f"{m['sampled_peak_rss_bytes']/MIB:.1f}"])
    return table(["Backend", "Workers", "Version", "Docs/s", "p50 ms", "p95 ms", "p99 ms", "CPU ms/doc", "Peak RSS MiB"], rows)


def sdk_samples(lines):
    samples = defaultdict(list)
    for line in lines:
        if not line.startswith("BenchmarkSDK/"):
            continue
        parts = line.split()
        _, case, size, path = parts[0].split("/")
        if parts[3::2] != ["ns/op", "MB/s", "B/op", "allocs/op"]:
            raise ValueError("unexpected SDK benchmark units")
        samples[case, int(size.removesuffix("B")), path.split("-")[0]].append((float(parts[2]), int(parts[6])))
    expected = {(case, n, path) for case in ("allow", "deny", "escaped") for n in (1024, 65536, MIB)
                for path in ("json", "direct")}
    if set(samples) != expected or any(len(group) != 3 for group in samples.values()):
        raise ValueError("incomplete SDK benchmark")
    return {key: tuple(map(median, zip(*group))) for key, group in samples.items()}


def sdk_timings():
    rows = []
    for adapter in ("bifrost", "kagent"):
        for backend in ("native", "wasm"):
            samples = sdk_samples((DATA / "go-sdk" / f"{adapter}-{backend}.txt").read_text().splitlines())
            for case, n, label in (("allow", 1024, "1 KiB"), ("allow", 65536, "64 KiB"),
                                   ("allow", MIB, "1 MiB"), ("escaped", MIB, "1 MiB escaped"),
                                   ("deny", MIB, "1 MiB deny")):
                old, old_bytes = samples[case, n, "json"]
                new, new_bytes = samples[case, n, "direct"]
                rows.append([adapter, backend, label, f"{old/1e6:.4f}", f"{new/1e6:.4f}",
                             f"{old/new:.2f}×", f"{old_bytes:,}", f"{new_bytes:,}"])
    return table(["SDK", "Backend", "Result", "JSON ms", "Direct ms", "Speedup", "JSON B/op", "Direct B/op"], rows)


def sdk_load(report):
    keys = [(sdk, host, n, path) for sdk in ("bifrost", "kagent") for host in ("native", "wasm")
            for n in (1, 4) for path in ("json", "direct")]
    samples = {(r["adapter"], r["backend"], r["workers"], r["path"]): r for r in report["measurements"]}
    if (report["tool_result_bytes"] != MIB or report["seconds"] != 3 or set(samples) != set(keys)
            or len(report["measurements"]) != len(keys)):
        raise ValueError("incomplete or changed SDK load matrix")
    rows = []
    for key in keys:
        m = samples[key]
        if not 0 < m["latency_samples"] <= m["operations"]:
            raise ValueError("missing SDK latency samples")
        rows.append([*key, f"{m['ops_s']:,.0f}",
                     *(f"{m[k]/1000:.3f}" for k in ("p50_us", "p95_us", "p99_us", "cpu_us_op")),
                     f"{m['sampled_peak_rss_bytes']/MIB:.1f}"])
    return table(["SDK", "Host", "Workers", "Path", "Checks/s", "p50 ms", "p95 ms", "p99 ms", "CPU ms", "RSS MiB"], rows)


def render(card=CARD):
    def read(filename):
        return json.loads((DATA / filename).read_bytes())

    output = card.read_text(encoding="utf-8")
    if card == SDK_CARD:
        sections = (("sdk-timing", sdk_timings()), ("sdk-load", sdk_load(read("go-sdk/load.json"))))
    elif card == JSON_CARD:
        sections = (("go-inspect", go_inspect()), ("go-json-load", go_json_load(read("go-json/load.json"))))
    else:
        sections = (
            ("gateway", gateway(read("gateway.json"))),
            ("hooks", hooks(hook_rows())),
            ("load", load()),
            ("code", code(read("code-excerpts.json"))),
            ("uploads", uploads(read("spool-latency.json"), read("spool-memory.json"))),
        )
    for key, content in sections:
        before, start, rest = output.partition(f"<!-- {key} -->")
        _, end, after = rest.partition(f"<!-- /{key} -->")
        if not start or not end:
            raise ValueError(f"missing {key} table markers")
        output = f"{before}{start}\n{content}\n{end}{after}"
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check", action="store_true")
    modes.add_argument("--write", action="store_true")
    pages = {card: render(card) for card in (CARD, JSON_CARD, SDK_CARD)}
    if parser.parse_args().write:
        for card, output in pages.items():
            card.write_text(output, encoding="utf-8")
    elif any(card.read_text(encoding="utf-8") != output for card, output in pages.items()):
        sys.exit("Stale benchmark tables. Review the data and run python -I benchmarks/scorecard.py --write")
    else:
        print("Benchmark tables match the saved measurements.")
