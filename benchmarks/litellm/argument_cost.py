"""Compare installed pre-call hooks on identical, prebuilt requests on one runner."""
import argparse
import asyncio
import cProfile
import hashlib
import json
import os
import platform
import pstats
import random
import statistics
import subprocess
import sys
import threading
import time
import unittest
from importlib.metadata import version
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SEED = 20261211
BASELINE = "a28ae7583ea841e1fadea3ec5ee94bc38daff227"


def fixtures():
    from routes import payload
    def request(field, size=32, hit=False):
        return json.loads(payload("chat", field, size, deny=hit))

    big = 1 << 20
    yield "async pass-through", "noop", request("text"), "allow"
    yield "model-name check", "metadata", request("text"), "allow"
    yield "32 B free text, plain hook", "plain", request("text"), "allow"
    yield "32 B free text, agent hook", "agent", request("text"), "allow"
    for size, label in ((32, "32 B"), (1024, "1 KiB"), (65536, "64 KiB"), (big, "1 MiB")):
        yield f"{label} tool argument", "agent", request("argument", size), "allow"
    yield "1 MiB free text", "agent", request("text", big), "allow"
    yield "1 MiB tool result", "agent", request("result", big), "allow"
    yield "1 MiB argument, 64 rules", "many", request("argument", big), "allow"
    yield "1 MiB escaped late match", "agent", request("argument", big, True), "block"
    text = "line of ordinary notes. " * (big // 24)
    for label, arg, expected in (
        ("1 MiB early match", json.dumps({"note": "DEMO-123456 " + text}), "block"),
        ("1 MiB literal late match", json.dumps({"note": text + " DEMO-123456"}), "block"),
        ("1 MiB nested argument", json.dumps({"params": {"note": text, "limit": 16}}), "allow"),
        ("1 MiB escaped content", json.dumps({"note": text + '\n"last line"'}), "allow"),
        ("64 KiB newline-heavy argument", json.dumps({"note": "one row\n" * 8192}), "allow"),
        ("small mixed JSON", '{"opts":{"count":12,"stream":true},"tags":["red","blue"]}', "allow"),
        ("small JSON with duplicate key", '{"x":"a","x":"b"}', "unsupported"),
        ("16 string members", json.dumps({str(i): "part" for i in range(16)}), "allow"),
        ("17 string members", json.dumps({str(i): "part" for i in range(17)}), "allow"),
    ):
        body = request("argument")
        body["messages"][1]["tool_calls"][0]["function"]["arguments"] = arg
        yield label, "agent", body, expected


def stage_profile(hook, body, samples):
    from streamredact_adapter import agent
    arg = body["messages"][1]["tool_calls"][0]["function"]["arguments"]
    parsed = agent._load_json(arg)
    fields = (arg, *agent._json_fields(parsed))
    encoded = [f.encode() for f in fields]
    def stage(fn):
        times = []
        for i in range(samples+4):
            start = time.perf_counter_ns()
            fn()
            if i >= 4:
                times.append((time.perf_counter_ns()-start)/1000)
        return statistics.median(times)

    result = {"reference_json_load_us": stage(lambda: agent._load_json(arg)),
              "decoded_field_iteration_us": stage(lambda: list(agent._json_fields(parsed))),
              "field_utf8_encode_us": stage(lambda: [f.encode() for f in fields]),
              "rust_scan_all_preencoded_fields_us": stage(
                  lambda: [hook.scanner.scanner.scan_chunks([f]) for f in encoded])}
    if hasattr(agent, "_tool_string_fields"):
        if agent._tool_string_fields(arg) != list(agent._json_fields(parsed)):
            raise ValueError("native profile fixture does not match reference fields")
        result["native_string_fields_us"] = stage(lambda: agent._tool_string_fields(arg))
    profiler = cProfile.Profile()
    profiler.enable()
    for _ in range(samples):
        hook.inspect(body)
    profiler.disable()
    stats = pstats.Stats(profiler)
    result["profile_calls"] = samples
    result["top_self_time_ms"] = [
        [Path(name[0]).name, name[2], count, 1000 * own]
        for name, (_, count, own, _, _) in sorted(stats.stats.items(), key=lambda item: -item[1][2])[:8]]
    return result


async def measure(samples, epoch):
    from litellm.exceptions import GuardrailRaisedException
    from streamredact_adapter.litellm import StreamRedact
    from hooks import passthrough

    async def metadata(user, cache, data, call_type):
        if data.get("model") != "openai/gpt-4o-mini":
            raise ValueError("unexpected model")
        return data

    def guard(patterns, agent_mode):
        return StreamRedact(guardrail_name="bench", dlp_patterns=patterns, dlp_proximity=[],
                         dlp_agent_mode=agent_mode)

    pattern = r"\bDEMO-[0-9]{6}\b"
    single = guard([pattern], True)
    hooks = {"noop": passthrough, "metadata": metadata, "agent": single.async_pre_call_hook,
             "plain": guard([pattern], False).async_pre_call_hook,
             "many": guard([rf"EXAMPLE{i:03}-[0-9]{{6}}" for i in range(63)] + [pattern], True).async_pre_call_hook}
    rows = {}
    cases = list(fixtures())
    random.Random(SEED + epoch).shuffle(cases)
    for label, kind, body, expected in cases:
        times = []
        for i in range(samples+8):
            start = time.perf_counter_ns()
            try:
                await hooks[kind](None, None, body, "acompletion")
                outcome = "allow"
            except GuardrailRaisedException as exc:
                outcome = "block" if "Request matched DLP policy" in str(exc) else "unsupported"
            us = (time.perf_counter_ns()-start) / 1000
            if outcome != expected:
                raise ValueError(f"{label}: expected {expected}, got {outcome}")
            if i >= 8:
                times.append(us)
        rows[label] = {"hook": kind, "decision": expected, "us": times,
                       "fixture_sha256": hashlib.sha256(json.dumps(body).encode()).hexdigest()}
    body = next(body for label, _, body, _ in cases if label == "1 MiB tool argument")
    return {"measurements": rows, "profile": stage_profile(single, body, samples)}


def http_cases(path, count):
    import httpx
    from routes import Provider, Received, endpoint, measure as measure_http, payload, ready
    rows = []
    with Provider() as mock, httpx.Client(timeout=35, trust_env=False) as client:
        mock.bodies = Received()
        server = threading.Thread(target=mock.serve_forever, daemon=True)
        server.start()
        try:
            with endpoint("python", mock.server_port, True, False, installed=path) as target:
                ready(client, target, "chat")
                for size in (32, 1 << 20):
                    for concurrency in (1, 8):
                        for hit in (False, True):
                            raw = payload("chat", "argument", size, deny=hit)
                            result = measure_http(client, target, "chat", raw, concurrency, count, mock, hit, None)
                            rows.append({"field_bytes": size, "clients": concurrency, "hit": hit, **result})
        finally:
            mock.shutdown()
            server.join()
    return rows


def worker(args):
    path = args.installed.resolve()
    sys.path[:0] = [str(path), str(HERE), str(ROOT / "integration")]
    from streamredact_adapter import agent
    from streamredact_native import streamredact_native as native
    for module in (agent, native):
        if not Path(module.__file__).resolve().is_relative_to(path):
            raise RuntimeError(f"{module.__name__} came from the wrong installation")
    if args.wire:
        suite = unittest.defaultTestLoader.loadTestsFromNames([
            "test_agent.AgentPolicyTests", "test_agent_wire.AgentWireTests.test_large_and_small_tool_arguments_reach_provider_only_on_allow"])
        if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
            raise SystemExit(1)
        return
    report = asyncio.run(measure(args.samples, args.epoch))
    report["http"] = http_cases(path, args.requests)
    report["sha256"] = {m.__name__: hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest() for m in (agent, native)}
    args.output.write_text(json.dumps(report))


def compare(args):
    dest = args.output
    dest.mkdir(parents=True, exist_ok=True)
    arms = {"before": args.before, "after": args.after}
    def launch(arm, *extra):
        subprocess.run([sys.executable, "-I", __file__, "--installed", arms[arm], *extra], check=True)
    for arm in arms:
        launch(arm, "--wire")
    runs = {name: [] for name in arms}
    for epoch, order in enumerate((("before", "after"), ("after", "before"))):
        for arm in order:
            out = dest / f"{arm}-{epoch}.json"
            launch(arm, "--samples", str(args.samples), "--requests", str(args.requests), "--epoch", str(epoch), "--output", out)
            runs[arm].append(json.loads(out.read_text()))
    print("### LiteLLM pre-call time on decoded Chat Completions requests\n")
    print("| Use case | Decision | Before µs | After µs | Before / after |")
    print("|---|---|---:|---:|---:|")
    rows = {}
    for name in runs["before"][0]["measurements"]:
        entries = [r["measurements"][name] for pair in runs.values() for r in pair]
        if len({(r["fixture_sha256"], r["decision"], r["hook"]) for r in entries}) != 1:
            raise ValueError(f"different fixtures or outcomes for {name}")
        medians = {arm: statistics.median([v for r in epochs for v in r["measurements"][name]["us"]]) for arm, epochs in runs.items()}
        rows[name] = medians
        b, a = medians["before"], medians["after"]
        print(f"| {name} | {entries[0]['decision']} | {b:.2f} | {a:.2f} | {b/a:.2f}× |")
    print("\n### Profile of the 1 MiB allowed argument (independent stage medians, µs)\n")
    for arm, epochs in runs.items():
        stages = {k: statistics.median(e["profile"][k] for e in epochs)
                  for k in epochs[0]["profile"] if k.endswith("_us")}
        print(f"* {arm}: " + ", ".join(f"{k}={v:.2f}" for k, v in stages.items()))
    print("\n### Live Python proxy with the hook enabled (two passes)\n")
    print("| Field B | Clients | Decision | Before p50 ms | After p50 ms | Before req/s | After req/s |")
    print("|---:|---:|---|---:|---:|---:|---:|")
    http = {}
    for i, fixture in enumerate(runs["before"][0]["http"]):
        key = (fixture["field_bytes"], fixture["clients"], fixture["hit"])
        pair = {}
        for arm, epochs in runs.items():
            group = [epoch["http"][i] for epoch in epochs]
            if not all((r["field_bytes"], r["clients"], r["hit"]) == key for r in group):
                raise ValueError("inconsistent HTTP comparison")
            latencies = [v for r in group for v in r["latency_ms"]]
            pair[arm] = {"p50_ms": statistics.median(latencies),
                         "requests_s": len(latencies)/sum(r["samples"]/r["requests_s"] for r in group)}
        b, a = pair["before"], pair["after"]
        label = "block" if key[2] else "allow"
        http[f"{key[0]}-{key[1]}-{label}"] = pair
        print(f"| {key[0]} | {key[1]} | {label} | {b['p50_ms']:.2f} | {a['p50_ms']:.2f} | "
              f"{b['requests_s']:.1f} | {a['requests_s']:.1f} |")
    report = {"baseline": BASELINE, "candidate": os.getenv("GITHUB_SHA") or subprocess.check_output(
        ["git", "-C", ROOT, "rev-parse", "HEAD"], text=True).strip(), "rows_us": rows, "http": http, "samples_per_arm": 2*args.samples,
        "python": platform.python_version(), "platform": platform.platform(), "litellm": version("litellm"),
        "runner_image": os.getenv("ImageVersion"), "order": "ABBA", "seed": SEED}
    (dest / "comparison.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path)
    parser.add_argument("--after", type=Path)
    parser.add_argument("--installed", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--requests", type=int, default=48)
    parser.add_argument("--samples", type=int, default=128)
    parser.add_argument("--epoch", type=int, default=0)
    parser.add_argument("--wire", action="store_true")
    args = parser.parse_args()
    if args.requests < 8:
        parser.error("use at least eight requests per HTTP case")
    if args.samples < 1:
        parser.error("samples must be positive")
    if args.installed:
        worker(args)
    elif args.before and args.after and args.output:
        compare(args)
    else:
        parser.error("expected --before, --after and --output")
