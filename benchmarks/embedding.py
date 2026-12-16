"""Match 4 KiB reads on warmed native Rust and embedded Go/WASM workers."""
import argparse
import json
import os
import platform
from pathlib import Path

from load import ROOT
from native import measure


def matrix(out, seconds, go_backends=False):
    fixtures = {
        "log": b"Logs OK.",
        "source": (b"def compute(value): return value * 137 + 1234568\n"
                   b"if ready: print(compute(counter))\n# DEMO-12345x 4111111111111119\n"),
    }
    for label, seed in fixtures.items():
        data = (seed * ((1 << 20) // len(seed) + 1))[:1 << 20]
        for concurrency in (1, 4):
            if go_backends:
                for backend in (("wasm", "native") if concurrency == 1 else ("native", "wasm")):
                    env = dict(os.environ, STREAMREDACT_WASM=str(out / "scanner.wasm"),
                               STREAMREDACT_DURATION=f"{seconds}s", STREAMREDACT_LOAD=str(concurrency),
                               STREAMREDACT_TEST_BACKEND=backend)
                    cmd = [str(out / "go-load"), "-test.run=^TestFieldLoad$"]
                    yield dict(backend=backend, fixture=label, workers=concurrency,
                               **measure(cmd, data, seconds, env))
                continue
            for host in ("native", "go"):
                for version in (("before", "after") if concurrency == 1 else ("after", "before")):
                    base = out / version
                    env = dict(os.environ, STREAMREDACT_WASM=str(base / "scanner.wasm"),
                               STREAMREDACT_DURATION=f"{seconds}s", STREAMREDACT_LOAD=str(concurrency))
                    if host == "native":
                        cmd = [str(base / "load"), "0", "0", str(concurrency), str(seconds), "mixed"]
                    else:
                        cmd = [str(base / "go-load"), "-test.run=^TestFieldLoad$"]
                    yield dict(version=version, host=host, fixture=label, workers=concurrency,
                               **measure(cmd, data, seconds, env))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--go-backends", action="store_true")
    parser.add_argument("--seconds", type=float, default=3)
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error("duration must be positive")
    revision = "commit" if args.go_backends else "baseline"
    print(json.dumps({revision: (args.directory / revision).read_text().strip(),
                      "os": platform.system(), "arch": platform.machine(),
                      "field_bytes": 1 << 20, "read_bytes": 4096, "seconds": args.seconds,
                      "measurements": list(matrix((ROOT / args.directory).resolve(), args.seconds, args.go_backends))},
                     indent=2))
