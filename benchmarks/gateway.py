"""Measure direct versus guarded loopback HTTP with a synthetic Chat Completions gateway."""
import argparse
import asyncio
import hashlib
import json
import multiprocessing
import platform
import random
import socket
import time
from contextlib import contextmanager
from importlib.metadata import version
from math import ceil
from pathlib import Path
from statistics import median

import httpx
import psutil
import uvicorn
from streamredact_adapter import gateway
from streamredact_native import streamredact_native

POLICY = Path(__file__).resolve().parents[1] / "integration/gateway-policy.json"
PATH = "/v1/chat/completions"
REPLY = b'{"object":"chat.completion","choices":[{"message":{"role":"assistant","content":"ok"}}]}'
CLIENT = "benchmark-client"
UPSTREAM = "benchmark-upstream"
SEED = 20261209


def serve(sock, counts, upstream):
    async def mock(scope, receive, send):
        counts[0] += 1
        data = bytearray()
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return
            data.extend(event["body"])
            counts[1] += len(event["body"])
            if not event.get("more_body"):
                break
        auth = dict(scope["headers"]).get(b"authorization")
        valid = (scope["path"] == PATH and auth == f"Bearer {UPSTREAM}".encode()
                 and json.loads(data)["model"] == "demo")
        await send({"type": "http.response.start", "status": 200 if valid else 400,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(REPLY)).encode())]})
        await send({"type": "http.response.body", "body": REPLY})

    app = mock if upstream is None else gateway.create_gateway(
        gateway.load_agent_policy(POLICY), gateway="litellm", base_url=upstream, model="demo",
        token=UPSTREAM, client_token=CLIENT,
    )
    config = uvicorn.Config(app, lifespan="off" if upstream is None else "on", http="h11",
                            loop="asyncio", log_level="error", access_log=False, proxy_headers=False)
    uvicorn.Server(config).run(sockets=[sock])


@contextmanager
def server(ctx, counts, upstream=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        address = sock.getsockname()
        process = ctx.Process(target=serve, args=(sock, counts, upstream))
        process.start()
        try:
            deadline = time.monotonic() + 20
            while True:
                try:
                    with socket.create_connection(address, timeout=0.2):
                        break
                except OSError:
                    if not process.is_alive() or time.monotonic() > deadline:
                        raise RuntimeError("benchmark server startup failed") from None
                    time.sleep(0.02)
            yield f"http://127.0.0.1:{address[1]}", psutil.Process(process.pid)
        finally:
            process.terminate()
            process.join(timeout=5)
            if process.is_alive():
                process.kill()
                process.join()


def payload(size, suffix="ordinary text"):
    def encode(text):
        return json.dumps({"model": "demo", "messages": [{"role": "user", "content": text}]}).encode()

    return encode("x" * (size - len(encode(suffix)) - 1) + " " + suffix)


def summary(waves):
    ns = sorted(ns for wave in waves for ns in wave["latency_ns"])
    return {"requests": len(ns), "p50_ms": median(ns) / 1e6,
            "p95_ms": ns[ceil(len(ns) * .95) - 1] / 1e6, "p99_ms": ns[ceil(len(ns) * .99) - 1] / 1e6,
            "requests_s": 1e9 * len(ns) / sum(w["duration_ns"] for w in waves)}


async def measure(urls, counts, sidecar, size, clients, requests, rng):
    clean = payload(size)
    arms = {name: [] for name in urls}
    headers = {name: {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
               for name, token in (("direct", UPSTREAM), ("guarded", CLIENT))}

    async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
        async def post(arm):
            start = time.perf_counter_ns()
            reply = await client.post(urls[arm] + PATH, content=clean, headers=headers[arm])
            elapsed = time.perf_counter_ns() - start
            if reply.status_code != 200 or reply.content != REPLY:
                raise RuntimeError(f"{arm} failed with HTTP {reply.status_code}")
            return elapsed

        async def wave(arm):
            before = counts[:]
            start = time.perf_counter_ns()
            times = await asyncio.gather(*(post(arm) for _ in range(clients)))
            duration = time.perf_counter_ns() - start
            if counts[:] != [before[0] + clients, before[1] + clients * size]:
                raise RuntimeError("unexpected clean delivery count or body size")
            return {"duration_ns": duration, "latency_ns": times}

        for _ in range(8):
            for arm in arms:
                await wave(arm)

        def cpu():
            times = sidecar.cpu_times()
            return times.user + times.system

        start_cpu = cpu()
        rss = []
        for _ in range(requests // clients):
            for arm in rng.sample(list(arms), 2):
                arms[arm].append(await wave(arm))
                if arm == "guarded":
                    rss.append(sidecar.memory_info().rss)
        cpu_us = (cpu() - start_cpu) * 1e6 / requests
        before = counts[:]
        deny = await client.post(urls["guarded"] + PATH, content=payload(size, "DEMO-123456"),
                                 headers=headers["guarded"])
        if deny.status_code != 400 or counts[:] != before:
            raise RuntimeError("expected HTTP 400 and no mock request or body bytes")
    return {"body_bytes": size, "clients": clients, "sidecar_cpu_us_per_request": cpu_us,
            "sidecar_max_post_wave_rss_bytes": max(rss), "denied_status": deny.status_code,
            "denied_mock_requests": counts[0] - before[0], "denied_mock_bytes": counts[1] - before[1],
            "summary": {name: summary(waves) for name, waves in arms.items()}, "waves": arms}


async def run(requests):
    ctx = multiprocessing.get_context("spawn")
    counts = ctx.Array("q", [0, 0])
    rng = random.Random(SEED)
    with server(ctx, counts) as (mock, _), server(ctx, counts, mock) as (guarded, proc):
        cases = [await measure({"direct": mock, "guarded": guarded}, counts, proc, size, n, requests, rng)
                 for size in (4096, 65536) for n in (1, 8)]
    return {"platform": platform.platform(), "python": platform.python_version(), "seed": SEED,
            "versions": {p: version(p) for p in ("streamredact", "uvicorn", "httpx", "psutil")},
            "sha256": {m.__name__: hashlib.sha256(await asyncio.to_thread(Path(m.__file__).read_bytes)).hexdigest()
                       for m in (gateway, streamredact_native)},
            "policy": json.loads(await asyncio.to_thread(POLICY.read_bytes)), "warmup_waves": 8, "requests_per_arm": requests,
            "mock_requests_including_warmup": counts[0], "mock_bytes_including_warmup": counts[1],
            "cases": cases}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=256)
    args = parser.parse_args()
    if args.requests <= 0 or args.requests % 8:
        parser.error("request count must be positive and divisible by eight")
    print(json.dumps(asyncio.run(run(args.requests))))
