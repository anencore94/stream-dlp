"""Measure clean and rewritten Chat requests using an installed private extension."""
import argparse
import asyncio
import hashlib
import json
import platform
import random
from importlib.metadata import version
from math import ceil
from pathlib import Path
from statistics import median
from time import perf_counter_ns, process_time_ns
from unittest.mock import patch

import httpx
import private_policy
from streamredact_adapter.gateway import create_gateway
from streamredact_adapter.rules import load_agent_policy

POLICY = Path(__file__).resolve().parents[1] / "integration/gateway-policy.json"
SCOPE = {"type": "http", "method": "POST", "path": "/v1/chat/completions",
         "headers": [(b"authorization", b"Bearer client"), (b"content-type", b"application/json")]}
WARMUP = 8
SEED = 19
FILLER = "Inspect the Python API. Read README.md and summarize the build log. "


def payload(size, marker):
    def encode(text):
        return json.dumps({"model": "demo", "messages": [{"role": "user", "content": text}]},
                          separators=(",", ":")).encode()

    padding = size - len(encode(" " + marker))
    if padding < 0:
        raise ValueError("request size is too small")
    # Include unsuccessful uppercase I and P candidates for the raw byte scanner.
    content = (FILLER * (padding // len(FILLER) + 1))[:padding]
    return encode(content + " " + marker)


def rewrite(data):
    message = data["messages"][0]
    text = message["content"].replace("PRIVATE_LABEL", "[removed]").replace("INJECT_DLP", "DEMO-123456")
    if text == message["content"]:
        return data
    return {**data, "messages": [{**message, "content": text}]}


def allow(data):
    return "DENY_NATIVE" not in data["messages"][0]["content"]


class Arm:
    """Count bytes at the HTTP transport and verify contents outside the timed section."""

    def __init__(self, policy, **options):
        self.calls = self.received = 0
        self.native = options.get("native_hook")
        with patch("httpx.AsyncHTTPTransport", return_value=httpx.MockTransport(self.target)):
            self.app = create_gateway(policy, gateway="litellm", model="demo", client_token="client",
                                      base_url="https://mock.invalid", token="operator", **options)

    async def target(self, request):
        self.arrival = perf_counter_ns()
        self.calls += 1
        self.body = request.content
        self.received += len(self.body)
        return httpx.Response(200, headers={"content-type": "application/json"}, stream=httpx.ByteStream(b"{}"))

    async def run(self, raw, status, expected):
        event = {"type": "http.request", "body": raw}
        sent = []
        self.body = self.arrival = None
        previous = self.calls

        async def receive():
            nonlocal event
            if event is None:
                await asyncio.Event().wait()
            current, event = event, None
            return current

        async def send(response):
            if "status" in response:
                sent.append(response["status"])

        cpu, start = process_time_ns(), perf_counter_ns()
        await self.app(SCOPE, receive, send)
        duration, cpu = perf_counter_ns() - start, process_time_ns() - cpu
        if sent != [status] or self.calls - previous != int(expected is not None) or self.body != expected:
            raise RuntimeError(f"unexpected admission, status={sent}, transport calls={self.calls - previous}")
        return (self.arrival - start if self.arrival else None), duration, cpu, sent[0]


def paths():
    policy = load_agent_policy(POLICY)
    return {"baseline": Arm(policy), "python": Arm(policy, rewrite=rewrite, allow_if=allow),
            "native": Arm(policy, native_hook=private_policy.create_hook())}


async def denials(path, name, size):
    cases = [("DEMO-123456", 400)]
    if name != "baseline":
        cases += [("INJECT_DLP", 400), ("DENY_NATIVE", 403)]
    before = path.calls, path.received
    statuses = []
    for marker, status in cases:
        result = await path.run(payload(size, marker), status, None)
        statuses.append(result[-1])
    return {"calls": path.calls - before[0], "bytes": path.received - before[1], "statuses": statuses}


def summarize(samples):
    arrival, elapsed, cpu, _ = zip(*samples)
    return {"p50_us": median(arrival) / 1000, "p95_us": sorted(arrival)[ceil(.95 * len(samples))-1] / 1000,
            "cpu_us_per_exchange": sum(cpu) / len(samples) / 1000,
            "exchanges_s": 1e9 * len(samples) / sum(elapsed)}


def callback_costs(raw, native, count, rng):
    """Call just the private rewrite and veto pair on pre-built inputs."""
    data = json.loads(raw)

    def rust_pair():
        output = native.rewrite("chat", raw)
        return native.allow("chat", raw if output is None else output)

    callbacks = [("python", lambda: allow(rewrite(data))), ("native", rust_pair)]
    samples = {key: [] for key, _ in callbacks}
    for i in range(WARMUP + count):
        rng.shuffle(callbacks)
        for key, callback in callbacks:
            start = perf_counter_ns()
            accepted = callback()
            elapsed = perf_counter_ns() - start
            if accepted is not True:
                raise RuntimeError("unexpected callback veto")
            if i >= WARMUP:
                samples[key].append(elapsed)
    return {key: median(values) / 1000 for key, values in samples.items()}


async def measure(size, count, rng):
    arms = paths()
    checks = {name: await denials(arm, name, size) for name, arm in arms.items()}
    trials = {}
    for case, marker in (("clean", "ordinary text"), ("mask", "PRIVATE_LABEL")):
        raw = payload(size, marker)
        masked = raw.replace(b"PRIVATE_LABEL", b"[removed]")
        samples = {name: [] for name in arms}
        order = list(arms)
        for i in range(WARMUP + count):
            rng.shuffle(order)
            for name in order:
                sample = await arms[name].run(raw, 200, raw if name == "baseline" else masked)
                if i >= WARMUP:
                    samples[name].append(sample)
        trials[case] = {"admission": {key: summarize(values) for key, values in samples.items()},
                        "custom_pair_p50_us": callback_costs(raw, arms["native"].native, count, rng)}
    return {"bytes": size, "denials": checks, **trials}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=128)
    count = parser.parse_args().requests
    if count < 1:
        parser.error("positive request count required")
    rng = random.Random(SEED)
    report = {"streamredact": version("streamredact"), "private_policy": version("private-policy"),
              "python": platform.python_version(),
              "platform": platform.platform(), "httpx": httpx.__version__, "samples_per_arm": count,
              "seed": SEED, "warmup": WARMUP, "policy_sha256": hashlib.sha256(POLICY.read_bytes()).hexdigest(),
              "cases": [await measure(size, count, rng) for size in (4096, 65536, 1048576)]}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
