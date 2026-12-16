"""Measure first response body, completion, CPU and peak RSS for a scripted SSE stream."""

import argparse
import asyncio
import json
import math
import os
import platform
import resource
import subprocess
import sys
import time
from importlib.metadata import version
from unittest.mock import patch

import httpx

from streamredact_adapter.agent import AgentPolicy
from streamredact_adapter.gateway import create_gateway
from streamredact_native import Scanner

BODY = b'{"model":"demo","messages":[{"role":"user","content":"public"}],"stream":true}'
SCOPE = {"type": "http", "method": "POST", "path": "/v1/chat/completions", "headers": [
    (b"authorization", b"Bearer client"), (b"content-type", b"application/json")]}
END = b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'


def event(text):
    return b'data: {"choices":[{"index":0,"delta":{"content":"' + text + b'"},"finish_reason":null}]}\n\n'


class Reply(httpx.AsyncByteStream):
    def __init__(self, frame, count, denied):
        self.frame, self.count, self.denied = frame, count, denied

    async def __aiter__(self):
        for _ in range(self.count):
            await asyncio.sleep(0)
            yield self.frame
        if self.denied:
            yield event(b" DEMO-12")
            yield event(b"3456")
        yield END


async def call(app, *, denied=False):
    start = time.perf_counter_ns()
    first = status = None
    received = 0
    initial = True
    complete = False

    async def receive():
        nonlocal initial
        if initial:
            initial = False
            return {"type": "http.request", "body": BODY}
        await asyncio.Event().wait()

    async def send(message):
        nonlocal status, first, received, complete
        if message["type"] == "http.response.start":
            if status is not None or message["status"] != (403 if denied else 200):
                raise RuntimeError("unexpected status or leaked successful headers")
            status = message["status"]
        elif chunk := message.get("body"):
            if denied and (b"abcdef" in chunk or b"DEMO" in chunk):
                raise RuntimeError("leaked a denied response")
            if first is None:
                first = time.perf_counter_ns()
            received += chunk.count(b"abcdef")
            complete |= chunk.endswith(b"data: [DONE]\n\n")

    await app(SCOPE, receive, send)
    if first is None or status is None or (not denied and not complete):
        raise RuntimeError("incomplete response")
    return (first - start) / 1e6, (time.perf_counter_ns() - start) / 1e6, received


def percentile(values, fraction):
    return round(sorted(values)[math.ceil(len(values) * fraction) - 1], 3)


async def measure(size, delta, clients, rounds, guard):
    part = b"abcdef" + b"x" * (delta - 6)
    frame = event(part)
    count = size // delta
    denied = False

    async def respond(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=Reply(frame, count, denied))

    with patch("httpx.AsyncHTTPTransport", return_value=httpx.MockTransport(respond)):
        app = create_gateway(AgentPolicy(Scanner([r"DEMO-[0-9]{6}"], [])), gateway="litellm",
                             base_url="https://mock.test", model="demo", token="upstream",
                             client_token="client", inspect_output=guard,
                             max_in_flight=clients + 1, max_streams=clients)
    if guard:
        denied = True
        await call(app, denied=True)
        denied = False
    if (await call(app))[2] != count:
        raise RuntimeError("wrong warmup content")
    results = []
    cpu = time.process_time()
    start = time.perf_counter()
    for _ in range(rounds):
        results.extend(await asyncio.gather(*(call(app) for _ in range(clients))))
    elapsed = time.perf_counter() - start
    cpu = time.process_time() - cpu
    if any(n != count for _, _, n in results):
        raise RuntimeError("content lost in transit")
    ttft, latency, _ = zip(*results)
    scale = 1024**2 if sys.platform == "darwin" else 1024
    return {"bytes": size, "delta": delta, "clients": clients, "guard": guard, "requests": len(results),
            "first_p50_ms": percentile(ttft, .5), "first_p95_ms": percentile(ttft, .95),
            "complete_p95_ms": percentile(latency, .95), "requests_s": round(len(results) / elapsed, 2),
            "cpu_ms_req": round(cpu * 1000 / len(results), 3),
            "peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / scale, 2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=40, help="minimum requests per cell")
    parser.add_argument("--cell", nargs=4, type=int, metavar=("SIZE", "DELTA", "CLIENTS", "GUARD"))
    args = parser.parse_args()
    if args.requests < 1:
        parser.error("use a positive request count")
    if args.cell:
        size, delta, clients, guard = args.cell
        print(json.dumps(asyncio.run(measure(size, delta, clients, math.ceil(args.requests / clients), bool(guard)))))
        return
    rows = []
    for size, delta in ((32768, 256), (1048576, 8192)):
        for clients in (1, 8):
            for guard in (0, 1):
                # A fresh process per cell keeps peak RSS independent of earlier measurements.
                cmd = [sys.executable, "-I" if sys.flags.isolated else "-s", os.path.realpath(__file__),
                       "--requests", str(args.requests),
                       "--cell", str(size), str(delta), str(clients), str(guard)]
                rows.append(json.loads(subprocess.check_output(cmd)))
    print(json.dumps({"package": version("streamredact"), "python": platform.python_version(),
                      "platform": platform.platform(), "httpx": httpx.__version__, "rows": rows}, indent=2))


if __name__ == "__main__":
    main()
