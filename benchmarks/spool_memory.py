"""Measure concurrent allowed uploads in isolated gateway processes with fixed ASGI chunking."""

import argparse
import asyncio
from contextlib import redirect_stdout
import gc
import hashlib
from importlib.metadata import version
import itertools
import json
from pathlib import Path
import platform
import random
import selectors
import statistics
import subprocess
import sys
from tempfile import SpooledTemporaryFile
from unittest.mock import patch

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chat_ingress import Fixture, KIB, MIB, SCOPE, peak_rss_bytes

WIDTH = 16 * KIB
LIMITS = [0, 64 * KIB, 256 * KIB, MIB]
CLIENTS = [1, 4, 8]


def mark(stage, **metrics):
    # Pause the event loop while all outstanding request objects are live. The
    # external sampler takes a synchronous RSS reading here and resumes the run.
    print(json.dumps({"stage": stage, **metrics}), flush=True)
    if sys.stdin.readline() != "continue\n":
        raise RuntimeError("memory sampler disconnected")


async def worker(limit, clients):
    with redirect_stdout(sys.stderr):
        from litellm.proxy.common_utils.http_parsing_utils import read_request_body
        from starlette.requests import Request
        from streamredact_adapter.ingress import ChatDlpIngress
        from streamredact_adapter.litellm import StreamRedact

        guard = StreamRedact(guardrail_name="bench", dlp_patterns=[r"\bWHEEL-[0-9]{6}\b"],
                          dlp_proximity=[("origin", "target", 10)])
    f = Fixture(MIB, WIDTH, False)
    files = []
    received = [0] * clients

    def new_spool(**kwargs):
        held = SpooledTemporaryFile(**kwargs)
        files.append(held)
        return held

    upload_gate, parsed_gate = asyncio.Barrier(clients), asyncio.Barrier(clients)
    finished = 0

    async def parsed(scope, receive, send):
        nonlocal finished
        request = Request(scope, receive)
        data = await read_request_body(request)
        await guard.async_pre_call_hook(None, None, data, "acompletion")
        content = data["messages"][0]["content"]
        if not content.endswith(" Wheel-12345x!"):
            raise AssertionError("wrong provider-bound text")
        if await parsed_gate.wait() == 0:
            if any(not file.closed for file in files):
                raise AssertionError("request spool remained open after replay")
            mark("after_pre_call", parsed_requests=clients)
        # Keep all Request objects and parsed provider-bound messages alive until
        # the elected coroutine's external RSS sample is acknowledged.
        await parsed_gate.wait()
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"ok"})
        finished += 1

    app = ChatDlpIngress(parsed, guard.scanner, spool_memory_bytes=limit) if limit else parsed

    async def one_request(index):
        chunks = f.chunks()
        status = None

        async def receive():
            if received[index] == MIB - WIDTH:
                if await upload_gate.wait() == 0:
                    written_ram = sum(file.tell() for file in files if not file._rolled)
                    written_disk = sum(file.tell() for file in files if file._rolled)
                    received_total = sum(received)
                    assert received_total == clients * (MIB - WIDTH)
                    assert len(files) == (clients if limit else 0)
                    assert all(file._rolled == (limit < MIB - WIDTH) for file in files)
                    staged = received_total - written_ram - written_disk if limit else 0
                    assert 0 <= staged <= clients * 64 * KIB
                    mark("before_last_chunk", client_body_bytes_received=received_total,
                         ram_spool_bytes=written_ram, disk_spool_bytes=written_disk,
                         staged_write_bytes=staged, rolled_files=sum(file._rolled for file in files))
                await upload_gate.wait()
            # Copy the first and last chunks too, since they originate from
            # shared fixture literals; each request owns its received buffers.
            chunk = next(chunks)
            if received[index] in (0, MIB - WIDTH):
                chunk = memoryview(chunk).tobytes()
            received[index] += len(chunk)
            return {"type": "http.request", "body": chunk, "more_body": received[index] < MIB}

        async def send(event):
            nonlocal status
            if event["type"] == "http.response.start":
                status = event["status"]

        await app(dict(SCOPE), receive, send)
        if status != 200 or received[index] != MIB:
            raise AssertionError((status, received[index]))

    gc.collect()
    mark("idle", hwm_bytes=peak_rss_bytes())
    with patch("streamredact_adapter.ingress.SpooledTemporaryFile", new_spool):
        await asyncio.gather(*(one_request(i) for i in range(clients)))
    if finished != clients:
        raise AssertionError("missing allowed requests")
    print(json.dumps({"stage": "done", "completed": finished, "hwm_bytes": peak_rss_bytes()}), flush=True)


def measure(limit, clients):
    command = [sys.executable, "-I", __file__, "--worker", str(limit), str(clients)]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        proc = psutil.Process(child.pid)
        result = {}
        maximum = 0
        samples = 0
        with selectors.DefaultSelector() as poller:
            poller.register(child.stdout, selectors.EVENT_READ)
            while True:
                if not poller.select(timeout=0.001):
                    if result:
                        maximum = max(maximum, proc.memory_info().rss)
                        samples += 1
                    continue
                line = child.stdout.readline()
                if not line:
                    raise RuntimeError(f"worker exited early with status {child.wait()}")
                message = json.loads(line)
                stage = message.pop("stage")
                if stage == "done":
                    result[stage] = message
                    break
                rss = proc.memory_info().rss
                result[stage] = {**message, "rss_bytes": rss}
                maximum = max(maximum, rss)
                child.stdin.write("continue\n")
                child.stdin.flush()
        if child.wait() or list(result) != ["idle", "before_last_chunk", "after_pre_call", "done"]:
            raise RuntimeError("incomplete memory trace")
        result.update(sampled_peak_rss_bytes=maximum, sampled_peak_minus_idle_bytes=maximum - result["idle"]["rss_bytes"],
                      asynchronous_samples=samples)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--worker", type=int, nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        asyncio.run(worker(*args.worker))
        return
    if args.repeats < 1:
        parser.error("repeats must be positive")

    from streamredact_adapter import ingress
    from streamredact_native import streamredact_native

    result = {
        "system": platform.platform(), "python": platform.python_version(), "litellm": version("litellm"),
        "psutil": psutil.__version__, "body_bytes": MIB, "chunk_bytes": WIDTH, "repeats": args.repeats,
        "seed": 8115, "poll_interval_ms": 1,
        "checkout_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent, text=True).strip(),
        "extension_sha256": hashlib.sha256(Path(streamredact_native.__file__).read_bytes()).hexdigest(),
        "middleware_sha256": hashlib.sha256(Path(ingress.__file__).read_bytes()).hexdigest(),
        "cases": [],
    }
    trials = {case: [] for case in itertools.product(CLIENTS, LIMITS)}
    order = list(trials)
    rng = random.Random(result["seed"])
    for _ in range(args.repeats):
        rng.shuffle(order)
        for clients, limit in order:
            sample = measure(limit, clients)
            trials[clients, limit].append(sample)
            print(f"Measured C={clients} threshold={limit} peak increment "
                  f"{sample['sampled_peak_minus_idle_bytes'] / MIB:.2f} MiB", file=sys.stderr, flush=True)
    for (clients, limit), samples in trials.items():
        result["cases"].append({
            "clients": clients, "threshold_bytes": limit or None,
            "path": "ingress_pre_call" if limit else "pre_call", "trials": samples,
            "median_sampled_peak_minus_idle_bytes": statistics.median(s["sampled_peak_minus_idle_bytes"] for s in samples),
        })
    payload = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.write_text(payload)
    else:
        sys.stdout.write(payload)


if __name__ == "__main__":
    main()
