"""Measure warmed Go Chat JSON inspection in one process per load case."""
import argparse
import json
import os
import platform
from pathlib import Path

from native import measure


def matrix(out, seconds):
    size = 1 << 20
    doc = json.dumps({"model": "demo", "messages": [
        {"role": "user", "content": "read the file"},
        {"role": "assistant", "tool_calls": [{"function": {
            "name": "read_file", "arguments": '{"path":"README.md"}'}}]},
        {"role": "tool", "content": "Logs OK." * (size // 8)},
    ]}, separators=(",", ":")).encode()
    for backend in ("native", "wasm"):
        for workers in (1, 4):
            for side in (("before", "after") if workers == 1 else ("after", "before")):
                env = dict(os.environ, STREAMREDACT_WASM=str(out / "scanner.wasm"),
                           STREAMREDACT_LOAD_JSON="1", STREAMREDACT_TEST_BACKEND=backend,
                           STREAMREDACT_LOAD=str(workers), STREAMREDACT_DURATION=f"{seconds}s")
                cmd = [str(out / side), "-test.run=^TestFieldLoad$"]
                yield dict(backend=backend, version=side, workers=workers,
                           **measure(cmd, doc, seconds, env))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--seconds", type=int, default=3)
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("duration must be positive")
    out = args.directory.resolve()
    print(json.dumps({"baseline": (out / "baseline").read_text().strip(),
                      "commit": (out / "commit").read_text().strip(),
                      "os": platform.system(), "arch": platform.machine(),
                      "tool_result_bytes": 1 << 20, "seconds": args.seconds,
                      "measurements": list(matrix(out, args.seconds))}, indent=2))
