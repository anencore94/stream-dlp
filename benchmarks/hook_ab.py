"""Randomized, same-process LiteLLM pre-call benchmark against a loopback mock."""
import argparse
from collections import Counter, defaultdict
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import socket
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time

from load import ROOT, payload, policy, percentile

sys.path.insert(0, str(ROOT / "integration"))
from verify import MASTER_KEY, Mock, request


CASES = {
    "short": (1024, 1, 12, False),
    "baseline": (65536, 1, 12, False),
    "long": (1048576, 1, 12, False),
    "many-rules": (65536, 32, 12, False),
    "dense": (65536, 8, 12, True),
    "wide-gap": (65536, 8, 48, True),
}
RULE_COUNT_SWEEP = {
    f"rules-{count}": (65536, count // 2, 12, False)
    for count in (2, 4, 8, 16, 32, 64)
}
ARMS = ("noop", "reference", "optimized")
PROVIDER_TIMEOUT = 30


class CountedProvider(Mock):
    def do_POST(self):
        with self.server.count_lock:
            self.server.posts += 1
        super().do_POST()


def proxy_environment(config_file):
    env = {key: os.environ[key] for key in ("PATH", "HOME")}
    paths = [ROOT / "benchmarks", ROOT / "integration", ROOT]
    env.update(
        PYTHONPATH=os.pathsep.join([*(str(path) for path in paths), os.environ.get("PYTHONPATH", "")]),
        LITELLM_MASTER_KEY=MASTER_KEY,
        LITELLM_LOCAL_MODEL_COST_MAP="True",
        LITELLM_RUST_FIRST="0",
        LITELLM_TELEMETRY="False",
        STREAMREDACT_HOOK_BENCH_CONFIG=str(config_file),
    )
    return env


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_ready(proxy, port):
    for _ in range(240):
        if proxy.poll() is not None:
            raise RuntimeError("proxy exited before readiness")
        try:
            if request(port, "/health/liveliness")[0] == 200:
                return
        except (OSError, ValueError):
            time.sleep(.25)
    raise RuntimeError("proxy readiness timed out")


def flags(case, arm, request_id):
    return {"streamredact_hook_bench": {"case": case, "arm": arm, "id": request_id}}


def input_body(text, case, arm, request_id):
    return json.dumps({
        "model": "demo",
        "messages": [{"role": "user", "content": text}],
        "metadata": flags(case, arm, request_id),
    }).encode()


def send(connection, body):
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {MASTER_KEY}"}
    started = time.perf_counter_ns()
    connection.request("POST", "/v1/chat/completions", body, headers)
    response = connection.getresponse()
    response.read()
    return response.status, time.perf_counter_ns() - started


def collect(connection, provider, cases, rounds, warmup, seed):
    rng = random.Random(seed)
    records = {}
    verification = set()
    request_id = 0

    def transact(text, case, arm, expected):
        nonlocal request_id
        request_id += 1
        posts_before = provider.posts
        status, elapsed = send(connection, input_body(text, case, arm, request_id))
        expected_calls = int(expected == 200)
        if status != expected or provider.posts - posts_before != expected_calls:
            raise RuntimeError(
                f"{case}/{arm}: got HTTP {status} with {provider.posts - posts_before} provider calls, "
                f"expected HTTP {expected} with {expected_calls}"
            )
        return request_id, elapsed

    for case, (_, _, gap, _) in cases.items():
        for arm in ARMS:
            blocked = 200 if arm == "noop" else 400
            for text, status in [
                ("demo000-123456", blocked),
                ("account000 / transfer000", blocked),
                (f"account000 {'x' * (gap + 1)} transfer000", 200),
            ]:
                item_id, _ = transact(text, case, arm, status)
                verification.add(item_id)

    for round_num in range(-warmup, rounds):
        order = list(cases)
        rng.shuffle(order)
        for case in order:
            size, _, _, dense = cases[case]
            text = payload(size, dense).decode("ascii")
            arm_order = list(ARMS)
            rng.shuffle(arm_order)
            for arm in arm_order:
                item_id, elapsed = transact(text, case, arm, 200)
                if round_num >= 0:
                    records[item_id] = {"round": round_num, "http_ns": elapsed}
    status, _ = send(connection, input_body("ordinary text", next(iter(cases)), "noop", 0))
    if status != 200:
        raise RuntimeError("sample flush request failed")
    return records, verification


def read_samples(path, records, verification):
    samples = [json.loads(line) for line in path.read_text().splitlines()]
    counts = Counter(row["id"] for row in samples)
    if any(counts[key] != 1 for key in records.keys() | verification):
        raise RuntimeError("expected exactly one pre-call sample for each measured or verification request")
    return [sample | records[sample["id"]] for sample in samples if sample["id"] in records]


def run(cases, rounds, warmup, seed):
    with TemporaryDirectory(prefix="streamredact-hook-ab-") as directory:
        temp = Path(directory)
        output = temp / "samples.jsonl"
        config_file = temp / "measurement.json"
        config_file.write_text(json.dumps({
            "samples_file": str(output),
            "cases": {name: dict(zip(("patterns", "proximity"), policy(count, gap), strict=True))
                      for name, (_, count, gap, _) in cases.items()},
        }))
        with ThreadingHTTPServer(("127.0.0.1", 0), CountedProvider) as provider:
            provider.posts = 0
            provider.count_lock = threading.Lock()
            server = threading.Thread(target=provider.serve_forever, daemon=True)
            server.start()
            port = free_port()
            config = temp / "config.yaml"
            config.write_text(f"""model_list:
  - model_name: demo
    litellm_params:
      model: openai/gpt-4o-mini
      api_base: http://127.0.0.1:{provider.server_port}/v1
      api_key: mock-only
litellm_settings:
  telemetry: false
guardrails:
  - guardrail_name: streamredact-hook-bench
    litellm_params:
      guardrail: hook_adapter.MeasuredDlp
      mode: pre_call
      default_on: true
""")
            # The config loader resolves module-path guardrails relative to the config.
            (temp / "hook_adapter.py").write_bytes((ROOT / "benchmarks/hook_adapter.py").read_bytes())
            command = [sys.executable, "-m", "litellm.proxy.proxy_cli", "--config", str(config),
                       "--host", "127.0.0.1", "--port", str(port), "--num_workers", "1"]
            log_path = temp / "proxy.log"
            with log_path.open("w") as log:
                proxy = subprocess.Popen(command, env=proxy_environment(config_file), stdout=log, stderr=log)
                try:
                    wait_ready(proxy, port)
                    connection = HTTPConnection("127.0.0.1", port, timeout=PROVIDER_TIMEOUT)
                    try:
                        records, verification = collect(connection, provider, cases, rounds, warmup, seed)
                    finally:
                        connection.close()
                except BaseException:
                    print(log_path.read_text()[-7000:], file=sys.stderr)
                    raise
                finally:
                    proxy.terminate()
                    try:
                        proxy.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proxy.kill()
                        proxy.wait()
                    provider.shutdown()
                    server.join()
        return read_samples(output, records, verification)


def summarize(samples):
    groups = defaultdict(list)
    for row in samples:
        groups[(row["case"], row["arm"])].append(row)
    for (case, arm), rows in sorted(groups.items()):
        metrics = {}
        for key in ("hook_wall_ns", "hook_cpu_ns", "binding_ns", "http_ns"):
            values = sorted(row[key] for row in rows)
            metrics[f"{key}_median"] = statistics.median(values)
            metrics[f"{key}_p95"] = percentile(values, .95)
            metrics[f"{key}_p99"] = percentile(values, .99)
        yield {"kind": "summary", "case": case, "arm": arm, "n": len(rows), **metrics}
    for case in sorted({row["case"] for row in samples}):
        by_arm = {arm: {row["round"]: row for row in groups[(case, arm)]} for arm in ARMS}
        for a, b in (("reference", "noop"), ("optimized", "noop"), ("reference", "optimized")):
            deltas = {
                f"{key}_median_delta": statistics.median(
                    row[key] - by_arm[b][round_num][key] for round_num, row in by_arm[a].items()
                )
                for key in ("hook_wall_ns", "hook_cpu_ns", "binding_ns", "http_ns")
            }
            yield {"kind": "paired", "case": case, "difference": f"{a}-{b}", **deltas}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=100)
    parser.add_argument("--warmup", type=int, default=10)
    parser.add_argument("--seed", type=int, default=48869)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--cases", nargs="+", choices=CASES.keys())
    selection.add_argument("--rule-count-sweep", action="store_true",
                           help="sweep 2–64 total rules on the same 64 KiB allow fixture")
    args = parser.parse_args()
    names = args.cases or list(CASES)
    if args.rounds <= 0 or args.warmup < 0 or len(set(names)) != len(names):
        parser.error("rounds must be positive, warmup nonnegative, and cases unique")
    cases = RULE_COUNT_SWEEP if args.rule_count_sweep else {name: CASES[name] for name in names}
    samples = run(cases, args.rounds, args.warmup, args.seed)
    print(json.dumps({"kind": "metadata", "schema": 1, "cases": cases, "rounds": args.rounds,
                      "warmup": args.warmup, "seed": args.seed, "verification_requests": len(cases) * len(ARMS) * 3}))
    for sample in samples:
        print(json.dumps({"kind": "sample", **sample}))
    for summary in summarize(samples):
        print(json.dumps(summary))


if __name__ == "__main__":
    main()
