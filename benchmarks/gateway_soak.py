"""Exercise an installed wheel with real LiteLLM and an isolated loopback provider."""

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
from test_litellm_unified import ROUTES, adjacent, call, proxy  # noqa: E402


def run(seconds):
    params = {"dlp_join_tool_results": True, "dlp_patterns": ["DEMO-[0-9]{6}"]}
    routes = list(ROUTES.items())
    process = psutil.Process()
    with proxy(params) as (port, provider), ThreadPoolExecutor(max_workers=4) as pool:
        start = time.monotonic()
        report_at = waves = blocked = allowed = 0
        worst_ms = 0.0
        while True:
            deny = waves % 2 == 0
            before = provider.snapshot()
            batch = []
            tick = time.monotonic()
            for i in range(4):
                index = (waves // 2 * 4 + i) % 6
                route, (path, _) = routes[index % 3]
                data = adjacent(route, "123456" if deny else "12345")
                data["stream"] = index >= 3
                batch.append(pool.submit(call, port, path, data))
            for future in batch:
                status, reply = future.result()
                if status != (400 if deny else 200) or (deny and b"pattern/0" not in reply):
                    raise RuntimeError(f"unexpected response in wave {waves}, status {status}")
            delta = tuple(a - b for a, b in zip(provider.snapshot(), before))
            if deny:
                if delta != (0, 0, 0):
                    raise RuntimeError(f"blocked traffic reached provider in wave {waves}: {delta}")
                blocked += len(batch)
            else:
                if delta[2] != len(batch) or delta[1] <= 0:
                    raise RuntimeError(f"missing allowed requests in wave {waves}: {delta}")
                allowed += len(batch)
                provider.bodies.clear()
            waves += 1
            now = time.monotonic()
            worst_ms = max(worst_ms, 1000 * (now - tick))
            elapsed = now - start
            done = elapsed >= seconds and waves % 2 == 0
            if elapsed >= report_at or done:
                rss = sum(child.memory_info().rss for child in process.children())
                print(json.dumps(dict(seconds=round(elapsed, 3), waves=waves, blocked=blocked,
                                      allowed=allowed, blocked_provider_bytes=0,
                                      allowed_body_bytes=provider.received, child_rss_kib=rss // 1024,
                                      max_wave_ms=round(worst_ms, 2), complete=done)), flush=True)
                report_at += 60
            if done:
                break
            time.sleep(max(0, tick + 1 - now))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=1800)
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("duration must be positive")
    run(args.seconds)
