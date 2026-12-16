"""Repeatedly saturate the same ASGI app against an in-process HTTPX transport."""
import argparse
import asyncio
import contextlib
import sys
import time
from pathlib import Path

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
from test_gateway_transport import TransportTests  # noqa: E402


async def run(seconds):
    start = time.monotonic()
    count = report_at = 0
    process = psutil.Process()
    print("seconds,cycles,streams_closed,rss_kib")
    async with contextlib.aclosing(TransportTests().saturation_cycles()) as cycles:
        async for _ in cycles:
            count += 1
            elapsed = time.monotonic() - start
            if elapsed >= report_at or elapsed >= seconds:
                print(f"{elapsed:.3f},{count},{count * 7},{process.memory_info().rss // 1024}", flush=True)
                report_at += 60
            if elapsed >= seconds:
                break
            await asyncio.sleep(0.5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=1800)
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("duration must be positive")
    asyncio.run(run(args.seconds))
