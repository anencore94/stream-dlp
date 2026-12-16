"""Time the installed apply_guardrail callback on LiteLLM's extracted inputs."""
import argparse
import asyncio
import json
import statistics
import time
from importlib.metadata import version
from pathlib import Path

from litellm.exceptions import GuardrailRaisedException
from streamredact_adapter.litellm import StreamRedactGuardrail


async def measure(samples):
    hook = StreamRedactGuardrail(guardrail_name="bench", dlp_patterns=[r"\bPROJECT-ORION\b"])
    rows = []
    for size in (32, 65536, 1 << 20):
        for match in (False, True):
            marker = "PROJECT-ORION" if match else "PROJECT-ORIOX"
            # A valid JSON argument with exactly size UTF-8 bytes, including its delimiters.
            argument = json.dumps({"note": ""}, separators=(",", ":"))
            note = "x" * (size - len(argument) - len(marker) - 1) + " " + marker
            argument = json.dumps({"note": note}, separators=(",", ":"))
            inputs = {"tool_calls": [{"function": {"name": "read_file", "arguments": argument}}]}
            times = []
            for index in range(samples + 8):
                start = time.perf_counter_ns()
                try:
                    result = await hook.apply_guardrail(inputs, {}, "request")
                except GuardrailRaisedException as exc:
                    elapsed = time.perf_counter_ns() - start
                    if not match or "pattern/0" not in str(exc):
                        raise
                else:
                    elapsed = time.perf_counter_ns() - start
                    if match or result["tool_calls"][0]["function"]["arguments"] != argument:
                        raise AssertionError("unexpected tool argument verdict or rewrite")
                if index >= 8:
                    times.append(elapsed / 1000)
            rows.append({"argument_bytes": size, "decision": "block" if match else "allow",
                         "median_us": statistics.median(times), "samples_us": times})
    return {"litellm": version("litellm"), "streamredact": version("streamredact"), "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("smoke", "full"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = asyncio.run(measure(128 if args.profile == "full" else 16))
    args.output.write_text(json.dumps(report) + "\n")
    for row in report["rows"]:
        print(f"{row['argument_bytes']} B {row['decision']}: {row['median_us']:.2f} µs")
