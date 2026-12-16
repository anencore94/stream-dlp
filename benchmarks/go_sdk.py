"""Measure in-process SDK validation and DLP, with or without serialization."""
import json
import os
import platform
import sys
from pathlib import Path

from native import measure


def matrix(out, seconds):
    for adapter in ("bifrost", "kagent"):
        for backend in ("native", "wasm"):
            for workers in (1, 4):
                for path in (("json", "direct") if workers == 1 else ("direct", "json")):
                    env = dict(os.environ, STREAMREDACT_WASM=str(out / "scanner.wasm"),
                               STREAMREDACT_LOAD=str(workers), STREAMREDACT_TEST_BACKEND=backend,
                               STREAMREDACT_SDK_PATH=path, STREAMREDACT_DURATION=f"{seconds}s")
                    cmd = [str(out / adapter), "-test.run=^TestSDKLoad$"]
                    yield dict(adapter=adapter, backend=backend, path=path, workers=workers,
                               **measure(cmd, b"", seconds, env))


if __name__ == "__main__":
    out = Path(sys.argv[1]).resolve()
    print(json.dumps({"commit": (out / "commit").read_text().strip(),
                      "os": platform.system(), "arch": platform.machine(),
                      "tool_result_bytes": 1 << 20, "seconds": 3,
                      "measurements": list(matrix(out, 3))}, indent=2))
