"""Time the installed LiteLLM pre-call callback on prebuilt decoded Chat requests."""
import argparse
import asyncio
import json
import platform
import random
import statistics
import time
from importlib.metadata import version
from pathlib import Path

from litellm.exceptions import GuardrailRaisedException
from streamredact_adapter.litellm import StreamRedact
from routes import SEED, payload, timings


async def passthrough(user_api_key_dict, cache, data, call_type):
    return data


async def run(published, full):
    rng = random.Random(SEED)
    rows = []
    for rule_count in ((1, 64) if full else (1,)):
        # The matching rule is last. The added bounded regexes never match these fixtures.
        patterns = [rf"EXAMPLE{i:03}-[0-9]{{6}}" for i in range(rule_count-1)] + [r"\bDEMO-[0-9]{6}\b"]
        hook = StreamRedact(guardrail_name="bench", dlp_patterns=patterns, dlp_proximity=[],
                         **({} if published else {"dlp_agent_mode": True}))
        for size in ((1024, 65536, 1048576) if full else (1024,)):
            for field in ("text", "argument", "result"):
                for hit in (False, True):
                    body = json.loads(payload("chat", field, size, deny=hit))
                    blocked = hit or (published and field != "text")
                    arms = {"noop": passthrough, "guarded": hook.async_pre_call_hook}
                    samples = {a: [] for a in arms}
                    for i in range((128 if full else 16)+4):
                        for arm in rng.sample(list(arms), 2):
                            start = time.perf_counter_ns()
                            try:
                                await arms[arm](None, None, body, "acompletion")
                                denied = False
                            except GuardrailRaisedException:
                                denied = True
                            ms = (time.perf_counter_ns()-start) / 1e6
                            if denied != (blocked and arm == "guarded"):
                                raise RuntimeError(f"unexpected callback outcome {field=} {arm=} {hit=}")
                            if i >= 4:
                                samples[arm].append(ms)
                    summary = {arm: timings(ms, sum(ms)/1000) for arm, ms in samples.items()}
                    rows.append({"rules": rule_count, "field_bytes": size, "field": field, "fixture_hit": hit,
                                 "guarded_blocked": blocked, "summary": summary, "latency_ms": samples,
                                 "median_paired_extra_ms": statistics.median(
                                    g-n for g,n in zip(samples["guarded"], samples["noop"]))})
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", choices=["published", "checkout"], required=True)
    parser.add_argument("--profile", choices=["smoke", "full"], required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    published = args.package == "published"
    if published != (version("streamredact") == "0.1.3"):
        parser.error("installed package does not match selection")
    result = {"schema": 1, "package": args.package, "profile": args.profile,
              "python": platform.python_version(), "litellm": version("litellm"), "streamredact": version("streamredact"),
              "seed": SEED, "rows": asyncio.run(run(published, args.profile == "full"))}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
