"""Compare allowed 1 MiB uploads across spool limits on a real loopback LiteLLM proxy."""
import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import redirect_stdout
import hashlib
from importlib.metadata import version
import json
import math
import multiprocessing
import os
from pathlib import Path
import platform
import random
import statistics
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "integration"))
from chat_ingress import Fixture, KIB, MIB
import test_chat_ingress as wire

_FIXTURE = Fixture(MIB, 16 * KIB, False)
_POOL = None


def start_clients(max_clients, fixture_key):
    # The sender lives outside the gateway process. IPC is outside all timers.
    global _POOL
    wire.MASTER_KEY = fixture_key
    _POOL = ThreadPoolExecutor(max_workers=max_clients)


def request_wave(port, mode, clients):
    release_ns = []

    def release():
        release_ns.append(time.perf_counter_ns())

    gate = threading.Barrier(clients, action=release, timeout=30)

    def request():
        gate.wait()
        started = time.perf_counter_ns()
        status, _ = wire.post(port, _FIXTURE.chunks(), mode)
        finished = time.perf_counter_ns()
        if status != 200:
            raise AssertionError(f"{mode} returned HTTP {status}")
        return finished - started, finished

    futures = [_POOL.submit(request) for _ in range(clients)]
    durations, finishes = zip(*(future.result() for future in futures))
    return {"mode": mode, "request_ns": durations, "wave_ns": max(finishes) - release_ns[0]}


def checked_wave(driver, port, mock, mode, clients, expected_bytes):
    before_calls, before_bytes = mock.snapshot()
    wave = driver.submit(request_wave, port, mode, clients).result()
    calls, body_bytes = mock.snapshot()
    posts, delivered = calls - before_calls, body_bytes - before_bytes
    if posts != clients or delivered <= 0:
        raise AssertionError(f"{mode}: {posts} mock connections, {delivered} body bytes for {clients} requests")
    if expected_bytes is not None and delivered != clients * expected_bytes:
        raise AssertionError(f"{mode}: expected {clients * expected_bytes} provider bytes, saw {delivered}")
    return dict(wave, provider_connections=posts, provider_body_bytes=delivered)


def stats(waves):
    samples = sorted(n for wave in waves for n in wave["request_ns"])
    return {
        "requests": len(samples),
        "waves": len(waves),
        "p50_ms": statistics.median(samples) / 1e6,
        "p95_ms": samples[math.ceil(len(samples) * .95) - 1] / 1e6,
        "requests_per_active_second": 1e9 * len(samples) / sum(wave["wave_ns"] for wave in waves),
    }


def run(args):
    from streamredact_adapter import ingress
    from streamredact_native import streamredact_native
    import uvicorn

    wire_digest = hashlib.sha256()
    for part in _FIXTURE.chunks():
        wire_digest.update(part)
    modes = {f"spool-{n}k": n * KIB for n in args.threshold_kib}
    limits = None
    arms = ["baseline", *modes]
    if args.with_limits:
        limits = {"spool_memory_bytes": MIB, "max_body_bytes": MIB, "max_in_flight": max(args.clients)}
        arms.append("limited")
    runs = []
    output = {
        "system": platform.platform(), "machine": platform.machine(),
        "logical_cpus": os.cpu_count(), "python": platform.python_version(),
        "checkout_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=HERE, text=True).strip(),
        "policy": {"patterns": [r"\bWHEEL-[0-9]{6}\b"], "proximity": [["origin", "target", 10]]},
        "streamredact": version("streamredact"), "litellm": version("litellm"), "uvicorn": uvicorn.__version__,
        "extension_sha256": hashlib.sha256(Path(streamredact_native.__file__).read_bytes()).hexdigest(),
        "middleware_sha256": hashlib.sha256(Path(ingress.__file__).read_bytes()).hexdigest(),
        "payload_bytes": _FIXTURE.size, "client_chunk_bytes": _FIXTURE.width,
        "payload_sha256": wire_digest.hexdigest(),
        "traffic": "all allowed, fresh chunked HTTP connection per request, synchronized closed-loop waves",
        "processes": "client threads in one process; one LiteLLM worker and loopback mock in another",
        "threshold_bytes": modes, "clients": args.clients, "warmup_waves_per_arm": args.warmups,
        "minimum_requests_per_campaign_arm": args.requests, "campaigns": args.campaigns,
        "seed": args.seed, "runs": runs,
    }
    if limits is not None:
        output["limited_arm_settings"] = limits
    with wire.live_gateway(spool_thresholds=modes, track_uploads=False, admission_limits=limits) as (port, mock, _probe), \
         ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"),
                             initializer=start_clients, initargs=(max(args.clients), wire.MASTER_KEY)) as driver:
        calibration = checked_wave(driver, port, mock, "baseline", 1, None)
        expected_bytes = output["provider_body_bytes_per_allow"] = calibration["provider_body_bytes"]
        for campaign in range(args.campaigns):
            rng = random.Random(args.seed + campaign)
            levels = list(args.clients)
            rng.shuffle(levels)
            for clients in levels:
                for block in range(-args.warmups, math.ceil(args.requests / clients)):
                    order = arms.copy()
                    rng.shuffle(order)
                    waves = [checked_wave(driver, port, mock, arm, clients, expected_bytes) for arm in order]
                    if block >= 0:
                        runs.append({"campaign": campaign, "clients": clients, "block": block, "waves": waves})
                print(f"Completed campaign {campaign + 1}, concurrency {clients}", file=sys.stderr, flush=True)

    summary = []
    for clients in args.clients:
        selection = [run for run in runs if run["clients"] == clients]
        for arm in arms:
            groups = [[] for _ in range(args.campaigns)]
            for block in selection:
                wave, = (wave for wave in block["waves"] if wave["mode"] == arm)
                groups[block["campaign"]].append(wave)
            summary.append({
                "clients": clients, "mode": arm, **stats([wave for group in groups for wave in group]),
                "campaign_p50_ms": [stats(group)["p50_ms"] for group in groups],
            })
    output["summary"] = summary
    return output


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--threshold-kib", nargs="+", type=int, default=[64, 256, 1024])
    p.add_argument("--clients", nargs="+", type=int, default=[1, 4, 8])
    p.add_argument("--with-limits", action="store_true",
                   help="add a 1 MiB spool with a 1 MiB body cap and slots equal to maximum clients")
    p.add_argument("--campaigns", type=int, default=2)
    p.add_argument("--requests", type=int, default=64, help="minimum measured requests per cell in each campaign")
    p.add_argument("--warmups", type=int, default=3, help="warm-up waves per arm and concurrency in each campaign")
    p.add_argument("--seed", type=int, default=9937)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if min(*args.clients, *args.threshold_kib, args.requests, args.campaigns) <= 0 or args.warmups < 0:
        p.error("clients, thresholds, campaigns and requests must be positive and warmups nonnegative")
    if len(set(args.clients)) != len(args.clients) or len(set(args.threshold_kib)) != len(args.threshold_kib):
        p.error("clients and thresholds must be unique")
    with redirect_stdout(sys.stderr):
        result = run(args)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    for row in result["summary"]:
        print(f"{row['clients']:2d} {row['mode']:14s} {row['p50_ms']:8.2f} {row['p95_ms']:8.2f} ms   "
              f"{row['requests_per_active_second']:6.1f} req/s")


if __name__ == "__main__":
    main()
