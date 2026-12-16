"""Run a synthetic A/B/A policy rollout against a loopback LiteLLM proxy."""
import argparse
import hashlib
import json
import math
import platform
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
from test_litellm_unified import ROUTES, call, proxy


def verify(before, after, blocked, count):
    delta = [a - b for a, b in zip(after, before)]
    if blocked:
        if delta != [0, 0, 0]:
            raise RuntimeError("denied traffic reached the provider")
    elif len(delta) != 3 or delta[2] != count or delta[1] <= 0:
        raise RuntimeError("unexpected clean delivery count")
    return delta


def batch(pool, port, provider, process, name, blocked, clients, waves):
    path, body = ROUTES[name]
    payload = body("x " * 512 + ("DEMO-123456" if blocked else "DEMO-123457"))

    def once(_):
        start = time.perf_counter()
        code, _ = call(port, path, payload)
        if code != (400 if blocked else 200):
            raise RuntimeError(f"{name} unexpected HTTP {code}")
        return 1000 * (time.perf_counter() - start)

    before = provider.snapshot()
    list(pool.map(once, range(clients)))
    verify(before, provider.snapshot(), blocked, clients)
    before = provider.snapshot()
    rss = []
    times = []
    for _ in range(waves):
        times.extend(pool.map(once, range(clients)))
        rss.append(process.memory_info().rss)
    delta = verify(before, provider.snapshot(), blocked, len(times))
    times.sort()
    return dict(route=name, blocked=blocked, requests=len(times), provider_delta=delta,
                latency_ms={f"p{x}": times[math.ceil(x * len(times) / 100) - 1] for x in (50, 95, 99)},
                rss_bytes=dict(first=rss[0], last=rss[-1], peak=max(rss)))


def measure(clients, waves):
    results = []
    with ThreadPoolExecutor(clients) as pool:
        for phase, rules in (("baseline", ["DEMO-123456"]), ("canary", ["DEMO-123456", "TRIAL-42"]),
                             ("restore", ["DEMO-123456"])):
            start = time.perf_counter()
            with proxy({"dlp_patterns": rules}) as (port, provider):
                child, = [c for c in psutil.Process().children() if "litellm.proxy.proxy_cli" in c.cmdline()]
                record = dict(phase=phase, controls=[], load=[],
                              rules_sha256=hashlib.sha256(json.dumps(rules).encode()).hexdigest())
                for name, (path, body) in ROUTES.items():
                    for text in ("DEMO-123456", "TRIAL-42", "DEMO-123457"):
                        before = provider.snapshot()
                        status, _ = call(port, path, body(text))
                        if status != (400 if text in rules else 200):
                            raise RuntimeError(f"{phase} {name} control failed")
                        verify(before, provider.snapshot(), text in rules, 1)
                        record["controls"].append([name, hashlib.sha256(text.encode()).hexdigest(), status])
                        if text in rules:
                            before = provider.snapshot()
                            code, _ = call(port, path, body(text) | {"stream": True})
                            if code != 400:
                                raise RuntimeError("streaming request was not denied")
                            verify(before, provider.snapshot(), True, 1)
                record["ready_and_verified_s"] = time.perf_counter() - start
                if phase == "canary":
                    provider.reply = "DEMO-123456"
                    for path, body in ROUTES.values():
                        for streaming in (False, True):
                            before = provider.snapshot()
                            _, reply = call(port, path, body("hello") | {"stream": streaming})
                            verify(before, provider.snapshot(), False, 1)
                            if b"pattern/0" not in reply or b"DEMO-" in reply or b"123456" in reply:
                                raise RuntimeError("expected a withheld reply")
                    provider.reply = "ok"
                    record["withheld_reply_checks"] = 6
                    record["load"] = [batch(pool, port, provider, child, name, blocked, clients, waves)
                                      for name in ROUTES for blocked in (False, True)]
                results.append(record)
    return dict(platform=platform.system(), arch=platform.machine(), python=platform.python_version(),
                versions={key: version(key) for key in ("streamredact", "litellm", "psutil")},
                clients=clients, waves=waves, phases=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, default=4)
    parser.add_argument("--waves", type=int, default=32)
    args = parser.parse_args()
    if not 1 <= args.clients <= 32 or not 1 <= args.waves <= 100000:
        parser.error("expected 1..32 clients and 1..100000 waves")
    print(json.dumps(measure(args.clients, args.waves)))
