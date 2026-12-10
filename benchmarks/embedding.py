"""Match 4 KiB reads on warmed native Rust and embedded Go/WASM workers."""
import argparse
import json
import os
import platform
from pathlib import Path

from load import ROOT
from native import measure


def matrix(out, seconds):
    fixtures = {
        "log": b"Logs OK.",
        "source": (b"def compute(value): return value * 137 + 1234568\n"
                   b"if ready: print(compute(counter))\n# DEMO-12345x 4111111111111119\n"),
    }
    for label, seed in fixtures.items():
        data = (seed * ((1 << 20) // len(seed) + 1))[:1 << 20]
        for concurrency in (1, 4):
            for host in ("native", "go"):
                for version in (("before", "after") if concurrency == 1 else ("after", "before")):
                    base = out / version
                    env = dict(os.environ, STREAM_DLP_WASM=str(base / "scanner.wasm"),
                               STREAM_DLP_DURATION=f"{seconds}s", STREAM_DLP_LOAD=str(concurrency))
                    if host == "native":
                        cmd = [str(base / "load"), "0", "0", str(concurrency), str(seconds), "mixed"]
                    else:
                        cmd = [str(base / "go-load"), "-test.run=^TestFieldLoad$"]
                    yield dict(version=version, host=host, fixture=label, workers=concurrency,
                               **measure(cmd, data, seconds, env))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--seconds", type=float, default=3)
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error("duration must be positive")
    print(json.dumps({"baseline": (args.directory / "baseline").read_text().strip(),
                      "os": platform.system(), "arch": platform.machine(),
                      "field_bytes": 1 << 20, "read_bytes": 4096, "seconds": args.seconds,
                      "measurements": list(matrix((ROOT / args.directory).resolve(), args.seconds))},
                     indent=2))
