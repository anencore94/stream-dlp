"""Time the Chat Completions ingress and measure request memory in fresh processes."""

import argparse
import asyncio
import gc
from contextlib import redirect_stdout
import hashlib
import importlib.metadata
import itertools
import json
import math
import os
from pathlib import Path
import platform
import random
import resource
import selectors
import statistics
import subprocess
from tempfile import SpooledTemporaryFile
import sys
import time
from unittest.mock import patch

import psutil

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
os.environ["LITELLM_TELEMETRY"] = "False"

KIB = 1024
MIB = 1024 * KIB
CASES = ((4 * KIB, KIB), (MIB, KIB), (MIB, 16 * KIB), (4 * MIB, 16 * KIB))
SPOOL_LIMIT = 64 * KIB
PREFIX = b'{"model":"demo","messages":[{"role":"user","content":"'
SUFFIX = b'"}]}'
MARKERS = {False: b" Wheel-12345x!", True: b" Wheel-123456!"}
SCOPE = {"type": "http", "method": "POST", "path": "/v1/chat/completions",
         "scheme": "http", "http_version": "1.1", "query_string": b"",
         "headers": [(b"content-type", b"application/json")]}


class Fixture:
    """Generate distinct incoming byte objects on demand without holding a full body."""

    def __init__(self, size, width, deny):
        assert size % width == 0 and 2 * width <= size
        self.size, self.width, self.deny = size, width, deny
        self.first = PREFIX + b" " * (width - len(PREFIX))
        tail = MARKERS[deny] + SUFFIX
        self.last = b" " * (width - len(tail)) + tail
        self.block = b" " * (width + 1)
        self.expected_status = 400 if deny else 200
        self.expected_verdict = "match" if deny else "allow"

    def chunks(self, *, field=False):
        yield self.first[len(PREFIX):] if field else self.first
        for _ in range(self.size // self.width - 2):
            yield self.block[1:]
        yield self.last[:-len(SUFFIX)] if field else self.last


class UnicodeFixture(Fixture):
    """Same snowman-containing text, literal UTF-8 or a JSON Unicode escape."""

    def __init__(self, escaped):
        self.encoded = (b"invoice " + (br"\u2603" if escaped else "☃".encode()) + b" ") * 8192
        self.decoded = ("invoice ☃ " * 8192).encode()
        self.body = PREFIX + self.encoded + SUFFIX
        self.size, self.width, self.deny = len(self.body), 4096, False
        self.expected_verdict, self.expected_status = "allow", 200

    def chunks(self, *, field=False):
        data = self.decoded if field else self.body
        for start in range(0, len(data), self.width):
            yield data[start:start + self.width]


class FixedDecision:
    """Replace the decoder with its known outcome to time the actual storage path."""

    def __init__(self, verdict):
        self.verdict = verdict

    def chat_stream(self):
        return self

    def push(self, chunk):
        pass

    def finish(self):
        return self.verdict


def operations(fixture):
    from litellm.exceptions import GuardrailRaisedException
    from litellm.proxy.common_utils.http_parsing_utils import read_request_body
    from starlette.requests import Request
    from streamredact_adapter.ingress import ChatDlpIngress
    from streamredact_adapter.litellm import StreamRedact

    guard = StreamRedact(guardrail_name="bench", dlp_patterns=[r"\bWHEEL-[0-9]{6}\b"],
                      dlp_proximity=[("origin", "target", 10)])
    scanner = guard.scanner

    async def parsed(scope, receive, send):
        data = await read_request_body(Request(scope, receive))
        status = 200
        try:
            await guard.async_pre_call_hook(None, None, data, "acompletion")
        except GuardrailRaisedException:
            status = 400
        await send({"type": "http.response.start", "status": status})
        await send({"type": "http.response.body", "body": b""})

    async def drain(scope, receive, send):
        count = 0
        while True:
            event = await receive()
            count += len(event["body"])
            if not event.get("more_body", False):
                break
        if count != fixture.size:
            raise AssertionError("incomplete replay")
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b""})

    def call(app):
        async def run():
            status = None
            chunks = fixture.chunks()
            remaining = fixture.size

            async def receive():
                nonlocal remaining
                chunk = next(chunks)
                remaining -= len(chunk)
                return {"type": "http.request", "body": chunk, "more_body": remaining > 0}

            async def send(event):
                nonlocal status
                if event["type"] == "http.response.start":
                    status = event["status"]

            # LiteLLM's parsed-request cache belongs to a single request.
            await app(dict(SCOPE), receive, send)
            if (status, remaining) != (fixture.expected_status, 0):
                raise AssertionError((status, remaining, fixture.expected_status))
        return run

    async def decode_scan():
        scan = scanner.chat_stream()
        for chunk in fixture.chunks():
            scan.push(chunk)
        result = scan.finish()
        if result != fixture.expected_verdict:
            raise AssertionError(result)

    async def field_scan():
        scan = scanner.scan()
        for chunk in fixture.chunks(field=True):
            scan.push(chunk)
        if (scan.finish() is not None) != fixture.deny:
            raise AssertionError("wrong decoded-field decision")

    return {
        "pre_call": call(parsed),
        "ingress_pre_call": call(ChatDlpIngress(parsed, scanner, spool_memory_bytes=SPOOL_LIMIT)),
        "decode_scan": decode_scan,
        "field_scan": field_scan,
        "hold_replay": call(ChatDlpIngress(drain, FixedDecision(fixture.expected_verdict),
                                           spool_memory_bytes=SPOOL_LIMIT)),
    }


def stats(samples):
    return {"p50_ms": statistics.median(samples) / 1e6,
            "p95_ms": sorted(samples)[math.ceil(0.95 * len(samples)) - 1] / 1e6,
            "samples_ns": samples}


async def latency(fixture, rounds):
    calls = operations(fixture)
    randomizer = random.Random(4489)
    samples = {name: [] for name in calls}
    for i in range(-3, rounds):
        names = list(calls)
        randomizer.shuffle(names)
        for name in names:
            started = time.perf_counter_ns()
            await calls[name]()
            elapsed = time.perf_counter_ns() - started
            if i >= 0:
                samples[name].append(elapsed)
    return {name: stats(values) for name, values in samples.items()}


async def observed_spool(fixture):
    # Instrument only this untimed request. fileno() would force a rollover.
    counters = {"ram_peak_bytes": 0, "disk_peak_bytes": 0,
                "write_calls_to_disk": 0, "bytes_replayed_from_spool": 0}

    class MeasuredSpool(SpooledTemporaryFile):
        def write(self, data):
            written = super().write(data)
            if self._rolled:
                counters["write_calls_to_disk"] += 1
                counters["disk_peak_bytes"] = max(counters["disk_peak_bytes"], self.tell())
            else:
                counters["ram_peak_bytes"] = max(counters["ram_peak_bytes"], self.tell())
            return written

        def read(self, n=-1):
            data = super().read(n)
            counters["bytes_replayed_from_spool"] += len(data)
            return data

    with patch("streamredact_adapter.ingress.SpooledTemporaryFile", MeasuredSpool):
        await operations(fixture)["ingress_pre_call"]()
    return counters


def peak_rss_bytes():
    high = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return high if sys.platform == "darwin" else high * KIB


async def memory_worker(path, fixture):
    with redirect_stdout(sys.stderr):
        run = operations(fixture)[path]
    gc.collect()
    initial = {"idle_rss_bytes": psutil.Process().memory_info().rss,
               "idle_hwm_bytes": peak_rss_bytes()}
    print(json.dumps(initial), flush=True)
    if not sys.stdin.readline():
        raise RuntimeError("sampler disconnected")
    started = time.perf_counter()
    count = 0
    while count < 8 or time.perf_counter() - started < 0.25:
        await run()
        count += 1
    print(json.dumps({"worker_hwm_bytes": peak_rss_bytes(), "requests": count}), flush=True)


def memory(path, fixture):
    command = [sys.executable, "-I", __file__, "--worker", path, str(fixture.size),
               str(fixture.width), str(int(fixture.deny))]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        result = json.loads(child.stdout.readline())
        proc = psutil.Process(child.pid)
        maximum = result["idle_rss_bytes"]
        child.stdin.write("\n")
        child.stdin.flush()
        # Observe the child externally. Timing samples come from a different pass.
        samples = 0
        with selectors.DefaultSelector() as selector:
            selector.register(child.stdout, selectors.EVENT_READ)
            while not selector.select(timeout=0.001):
                maximum = max(maximum, proc.memory_info().rss)
                samples += 1
        result.update(json.loads(child.stdout.readline()))
        if child.wait() or not samples:
            raise RuntimeError(f"memory worker failed, samples={samples}")
    result.update(sampled_peak_rss_bytes=maximum, samples=samples,
                  sampled_growth_bytes=maximum - result["idle_rss_bytes"])
    return result


async def batch_sweep(rounds):
    fixtures = []
    rng = random.Random(1024)
    for width in (KIB, 16 * KIB):
        fixture = Fixture(MIB, width, False)
        values = {"one_write_per_event": [], "coalesced": []}
        limits = {"one_write_per_event": 1, "coalesced": 64 * KIB}
        run = operations(fixture)["ingress_pre_call"]
        for i in range(-3, rounds):
            names = list(values)
            rng.shuffle(names)
            for name in names:
                with patch("streamredact_adapter.ingress._WRITE_BATCH", limits[name]):
                    started = time.perf_counter_ns()
                    await run()
                    elapsed = time.perf_counter_ns() - started
                if i >= 0:
                    values[name].append(elapsed)
        fixtures.append({"size_bytes": fixture.size, "chunk_bytes": width,
                         "latency": {name: stats(samples) for name, samples in values.items()}})
    return fixtures


def live_latency(rounds):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
    from test_chat_ingress import live_gateway, post

    samples = []
    with live_gateway(spool_thresholds={"stream-64k": SPOOL_LIMIT}) as (port, mock, _probe):
        rng = random.Random(7113)
        for size, width in (CASES[0], CASES[2]):
            for deny in (False, True):
                fixture = Fixture(size, width, deny)
                times = {"baseline": [], "stream": []}
                for i in range(-3, rounds):
                    modes = list(times)
                    rng.shuffle(modes)
                    for name in modes:
                        before_calls, before_bytes = mock.snapshot()
                        started = time.perf_counter_ns()
                        mode = "stream-64k" if name == "stream" else name
                        status, _ = post(port, fixture.chunks(), mode)
                        elapsed = time.perf_counter_ns() - started
                        calls, body_bytes = mock.snapshot()
                        if (calls - before_calls, body_bytes > before_bytes) != (int(not deny), not deny):
                            raise AssertionError("wrong provider egress")
                        if status != fixture.expected_status:
                            raise AssertionError((name, status, fixture.expected_status))
                        if i >= 0:
                            times[name].append(elapsed)
                samples.append({"size_bytes": size, "chunk_bytes": width, "last_chunk_deny": deny,
                                "latency": {name: stats(values) for name, values in times.items()}})
    return samples


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--output", type=Path, help="save JSON here, including finished cases during long runs")
    args.add_argument("--rounds", type=int, default=40)
    args.add_argument("--http-rounds", type=int, default=24)
    args.add_argument("--no-memory", action="store_true")
    args.add_argument("--worker", nargs=4, help=argparse.SUPPRESS)
    options = args.parse_args()
    if options.worker:
        name, size, width, deny = options.worker
        asyncio.run(memory_worker(name, Fixture(int(size), int(width), bool(int(deny)))))
        return
    if options.rounds < 1 or options.http_rounds < 0:
        args.error("rounds must be positive; http-rounds may also be zero")

    from streamredact_native import streamredact_native
    from streamredact_adapter import ingress
    result = {
        "system": platform.platform(), "python": platform.python_version(),
        "litellm": importlib.metadata.version("litellm"), "psutil": psutil.__version__,
        "extension_sha256": hashlib.sha256(Path(streamredact_native.__file__).read_bytes()).hexdigest(),
        "middleware_sha256": hashlib.sha256(Path(ingress.__file__).read_bytes()).hexdigest(),
        "spool_memory_bytes": SPOOL_LIMIT, "clients": 1, "warmup_per_case": 3,
        "rounds": options.rounds, "http_rounds": options.http_rounds, "cases": [],
    }
    def save():
        if options.output:
            options.output.write_text(json.dumps(result, indent=2) + "\n")

    for (size, width), deny in itertools.product(CASES, (False, True)):
        fixture = Fixture(size, width, deny)
        item = {"size_bytes": size, "chunk_bytes": width, "last_chunk_deny": deny,
                "latency": asyncio.run(latency(fixture, options.rounds)),
                "observed_spool": asyncio.run(observed_spool(fixture))}
        if not options.no_memory:
            item["memory"] = {p: memory(p, fixture) for p in ("pre_call", "ingress_pre_call", "decode_scan")}
        result["cases"].append(item)
        save()
        print(f"Verified {size} bytes, chunks {width}, verdict {fixture.expected_verdict}", file=sys.stderr)
    result["unicode_comparison"] = []
    for escaped in (False, True):
        unicode_fixture = UnicodeFixture(escaped)
        result["unicode_comparison"].append({
            "json_unicode_escapes": escaped, "wire_bytes": unicode_fixture.size,
            "decoded_field_bytes": len(unicode_fixture.decoded),
            "chunk_bytes": unicode_fixture.width,
            "latency": asyncio.run(latency(unicode_fixture, options.rounds)),
        })
    result["write_batch_comparison"] = asyncio.run(batch_sweep(options.rounds))
    save()
    if options.http_rounds:
        with redirect_stdout(sys.stderr):
            result["live_http"] = live_latency(options.http_rounds)
    save()
    if not options.output:
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
