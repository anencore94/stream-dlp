"""Instrumentation for the isolated loopback benchmark in hook_ab.py."""
from contextvars import ContextVar
import json
import os
from pathlib import Path
from time import perf_counter_ns, thread_time_ns

from guardrail import StreamRedact, inspect_messages
from streamredact_native import Scanner

BENCHMARK = json.loads(Path(os.environ["STREAMREDACT_HOOK_BENCH_CONFIG"]).read_text())
_SAMPLES = []
_CURRENT = ContextVar("hook_bench_current")


def save_samples():
    path = Path(BENCHMARK["samples_file"])
    path.write_text("".join(json.dumps(sample) + "\n" for sample in _SAMPLES))


class TimedScanner:
    def __init__(self, scanner, sample):
        self.scanner = scanner
        self.sample = sample

    def scan_chunks(self, chunks):
        started = perf_counter_ns()
        try:
            return self.scanner.scan_chunks(chunks)
        finally:
            self.sample["binding_ns"] += perf_counter_ns() - started


class MeasuredDlp(StreamRedact):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.backends = {
            name: {
                "optimized": Scanner(value["patterns"], [tuple(pair) for pair in value["proximity"]]),
                "reference": Scanner(value["patterns"], [tuple(pair) for pair in value["proximity"]], reference=True),
            }
            for name, value in BENCHMARK["cases"].items()
        }

    def inspect(self, data):
        backend, sample = _CURRENT.get()
        if backend is None:
            return False
        return inspect_messages(data, TimedScanner(backend, sample))

    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        key = data["metadata"]["streamredact_hook_bench"]
        if key["id"] == 0:
            save_samples()
            return data
        arm = key["arm"]
        case = key["case"]
        backend = None if arm == "noop" else self.backends[case][arm]
        sample = {"id": key["id"], "arm": arm, "case": case, "binding_ns": 0}
        token = _CURRENT.set((backend, sample))
        cpu_started = thread_time_ns()
        wall_started = perf_counter_ns()
        try:
            return await super().async_pre_call_hook(user_api_key_dict, cache, data, call_type)
        finally:
            sample["hook_wall_ns"] = perf_counter_ns() - wall_started
            sample["hook_cpu_ns"] = thread_time_ns() - cpu_started
            _CURRENT.reset(token)
            _SAMPLES.append(sample)
