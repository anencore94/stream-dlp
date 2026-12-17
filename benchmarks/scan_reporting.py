"""Time CLI scan including policy loading, file reads and JSON reporting, without startup."""
import io
import json
from pathlib import Path
from statistics import median
import tempfile
from time import perf_counter

from streamredact_adapter.cli import main


def run():
    hits = b"ID-123456 " * 1000
    pad = b"x" * (1024 * 1024 - len(hits))
    cases = [
        ("tiny", hits[:20], 2),
        ("clean", b"x" * 1048576, 0),
        ("one", pad + hits[:10], 1),
        ("early", hits + pad, 1000),
        ("late", pad + hits, 1000),
        ("lines", (b"x" * 1013 + b" ID-123456\n") * 1000, 1000),
    ]
    with tempfile.TemporaryDirectory() as folder:
        policy = Path(folder) / "rules.json"
        policy.write_text(json.dumps({"dlp_patterns": ["ID-[0-9]{6}"]}))
        path = Path(folder) / "data"
        args = ["scan", "--json", "--policy", str(policy), str(path)]
        print("case,bytes,findings,median_ms")
        for label, data, count in cases:
            path.write_bytes(data)
            times = []
            for _ in range(6):
                out = io.StringIO()
                start = perf_counter()
                status = main(args, out=out, err=io.StringIO())
                times.append((perf_counter() - start) * 1000)
                assert status == int(bool(count))
                assert len(out.getvalue().splitlines()) == count
            print(f"{label},{len(data)},{count},{median(times[1:]):.3f}", flush=True)


if __name__ == "__main__":
    run()
