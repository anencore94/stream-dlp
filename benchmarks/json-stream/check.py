"""Differential replay through the release example using generated, non-private data."""
import json
import random
import re
import subprocess
from pathlib import Path

demo = Path(__file__).resolve().parents[2] / "target/release/examples/json_stream"
rng = random.Random(82)
parts = ["x", " ", "DEMO-123456", "demo-1234567", "한", "🙂", "/", '"', "\\", "\n", "\x00"]
pattern = re.compile(r"DEMO-[0-9]{6}\b", re.ASCII | re.I)
for ascii_only in (False, True):
    values = ["".join(rng.choices(parts, k=rng.randrange(128))) for _ in range(5000)]
    obj = {"messages": [{"content": v, "metadata": [v, None, True, 0]} for v in values]}
    source = json.dumps(obj, ensure_ascii=ascii_only).encode()
    wire = source.replace(b"DEMO-", br"DEMO\u002D")
    result = subprocess.run([demo], input=wire, capture_output=True, check=True)
    assert json.loads(result.stdout) == {
        "messages": [{"content": pattern.sub("[ID]", v), "metadata": [v, None, True, 0]} for v in values]
    }
    print(f"ascii_only={ascii_only}, {len(wire)} wire bytes, {result.stderr.decode().strip()}")
