"""Measure ASGI entry through first upstream transport call, without opening a socket."""
import argparse
import asyncio
import gc
import hashlib
import json
import platform
import time
import tracemalloc
from importlib.metadata import version
from math import ceil
from pathlib import Path
from statistics import median
from unittest.mock import patch

import httpx
from streamredact_adapter.gateway import create_gateway
from streamredact_adapter.rules import load_agent_policy

POLICY = Path(__file__).resolve().parents[1] / "integration/gateway-policy.json"
SCOPE = {"type": "http", "method": "POST", "path": "/v1/chat/completions",
         "headers": [(b"authorization", b"Bearer client"), (b"content-type", b"application/json")]}


def events(size, chunk, text):
    def make(content):
        return json.dumps({"model": "demo", "messages": [{"role": "user", "content": content}]}).encode()
    raw = make("x" * (size - len(make(text)) - 1) + " " + text)
    return raw, [{"type": "http.request", "body": raw[i:i+chunk], "more_body": i+chunk < size}
                 for i in range(0, size, chunk)]


async def measure(size, chunk, count):
    expected, clean = events(size, chunk, "ordinary text")
    _, denied = events(size, chunk, "DEMO-123456")
    starts = []
    calls = 0

    async def target(request):
        nonlocal calls
        starts.append(time.perf_counter_ns() - start)
        calls += 1
        if request.content != expected:
            raise RuntimeError("forwarded unexpected body")
        return httpx.Response(200, headers={"content-type": "application/json"}, stream=httpx.ByteStream(b"{}"))

    with patch("httpx.AsyncHTTPTransport", return_value=httpx.MockTransport(target)):
        app = create_gateway(load_agent_policy(POLICY), gateway="litellm", model="demo",
                             base_url="https://mock.invalid", token="operator", client_token="client")

    async def run(parts, want):
        nonlocal start
        received, sent = iter(parts), []

        async def receive():
            part = next(received, None)
            if part is None:
                await asyncio.Event().wait()
            return part

        async def send(event):
            if "status" in event:
                sent.append(event["status"])

        start = time.perf_counter_ns()
        await app(SCOPE, receive, send)
        if sent != [want]:
            raise RuntimeError(f"unexpected response {sent}")

    start = 0
    await run(denied, 400)
    if calls:
        raise RuntimeError("denied bytes reached the transport")
    for _ in range(8):
        await run(clean, 200)
    starts.clear()
    gc.collect()
    cpu, wall = time.process_time_ns(), time.perf_counter_ns()
    for _ in range(count):
        await run(clean, 200)
    elapsed = time.perf_counter_ns() - wall
    process = time.process_time_ns() - cpu
    if len(starts) != count:
        raise RuntimeError("unexpected number of transport calls")
    p50, p95 = median(starts), sorted(starts)[ceil(.95 * count)-1]
    gc.collect()
    tracemalloc.start()
    await run(clean, 200)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {"bytes": size, "chunk_bytes": chunk, "p50_us": p50/1000, "p95_us": p95/1000,
            "cpu_us_per_exchange": process / count / 1000, "exchanges_s": count * 1e9 / elapsed,
            "python_peak_bytes": peak, "denied_transport_calls": 0}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=128)
    count = parser.parse_args().requests
    if count < 1:
        parser.error("positive request count required")
    report = {"streamredact": version("streamredact"), "python": platform.python_version(),
              "platform": platform.platform(), "httpx": httpx.__version__, "samples": count,
              "policy_sha256": hashlib.sha256(POLICY.read_bytes()).hexdigest(), "cases": []}
    for size in (4096, 65536, 1048576, 2097152):
        for chunk in dict.fromkeys((size, min(size, 16384))):
            report["cases"].append(await measure(size, chunk, count))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
