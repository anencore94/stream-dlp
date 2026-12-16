"""Compare local DLP verdicts over HTTP. This fixture is not an application server."""

import argparse
import hmac
import json
import math
import os
import secrets
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from threading import Barrier

import corpus
from run import metadata, score, scores

HOST = "127.0.0.1"
API = "/api/v1/scan"


def port():
    with socket.socket() as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


def config(proxy, api, token, rules):
    patterns = [{"name": f"lab{i}", "regex": "(?i)" + regex, "severity": "critical"}
                for i, regex in enumerate(corpus.custom_rules(rules))]
    return {
        "version": 1, "mode": "balanced", "fetch_proxy": {"listen": f"{HOST}:{proxy}"},
        "dlp": {"scan_env": False, "include_defaults": not rules, "patterns": patterns},
        "cross_request_detection": {
            "enabled": True, "action": "block",
            "fragment_reassembly": {"enabled": True, "max_buffer_bytes": 65536, "window_minutes": 5}},
        "logging": {"format": "json", "output": "stdout", "include_allowed": False, "include_blocked": False},
        "scan_api": {"listen": f"{HOST}:{api}", "auth": {"bearer_tokens": [token]},
                     "rate_limit": {"requests_per_minute": 60000, "burst": 8192},
                     "max_body_bytes": 2097152, "field_limits": {"text": 1100000},
                     "timeouts": {"scan": "10s", "read": "15s", "write": "15s"}},
    }


class ScanServer(ThreadingHTTPServer):
    # Eight clients connect together for each timed trial, alongside the control connection.
    request_queue_size = 32


def serve():
    from streamredact_adapter.sessions import SessionGuard
    from streamredact_native import Scanner

    api, token, rules = json.load(sys.stdin)
    scanner = Scanner(corpus.custom_rules(rules) if rules else corpus.COVERAGE, [])
    sessions = SessionGuard(scanner)
    turns = {}  # The client submits the fragment fixtures serially.

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True

        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != API or not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token):
                self.send_error(403)
                return
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 2097152:
                self.send_error(413)
                return
            doc = json.loads(self.rfile.read(length))
            data = doc["input"]["text"].encode()
            key = doc.get("context", {}).get("session_id")
            if key:
                turn = turns.get(key, 0)
                hit = sessions.inspect("lab", key, turn, data)
                turns[key] = turn + 1
            else:
                hit = scanner.scan_chunks([data]) is not None
            response = json.dumps({"status": "completed", "kind": "dlp",
                                   "decision": "deny" if hit else "allow"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    with ScanServer((HOST, api), Handler) as httpd:
        httpd.serve_forever()


@contextmanager
def server(binary, rules):
    api, proxy, token = port(), port(), secrets.token_hex(32)
    while proxy == api:
        proxy = port()
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryFile() as log:
        env = {"HOME": tmp, "PATH": os.defpath, "PIPELOCK_HOME": tmp}
        if binary:
            cfg = Path(tmp) / "pipelock.yaml"
            cfg.write_text(json.dumps(config(proxy, api, token, rules)))
            cmd = [str(binary), "run", "--config", str(cfg), "--listen", f"{HOST}:{proxy}"]
        else:
            cmd = [sys.executable, "-E", "-s", str(Path(__file__).resolve()), "--serve"]
        with subprocess.Popen(cmd, cwd=tmp, env=env, stdin=subprocess.PIPE, stdout=log, stderr=log) as proc:
            try:
                if not binary:
                    proc.stdin.write(json.dumps([api, token, rules]).encode())
                proc.stdin.close()
                for _ in range(200):
                    if proc.poll() is not None:
                        log.seek(0)
                        raise RuntimeError(log.read().decode(errors="replace").replace(token, "***")[-1200:])
                    try:
                        with socket.create_connection((HOST, api), timeout=0.1):
                            break
                    except OSError:
                        time.sleep(0.05)
                else:
                    raise TimeoutError("server did not become ready")
                yield api, token, proc.pid
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()


def body(text, session=None):
    data = {"kind": "dlp", "input": {"text": text}}
    if session:
        data["context"] = {"session_id": session}
    return json.dumps(data).encode()


def verdict(conn, token, data):
    conn.request("POST", API, data, {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    response = conn.getresponse()
    doc = json.loads(response.read())
    if (response.status != 200 or doc.get("status") != "completed" or doc.get("kind") != "dlp"
            or doc.get("decision") not in ("allow", "deny")):
        raise RuntimeError(f"unexpected scan response {response.status}: {str(doc)[:300]}")
    return doc["decision"] == "deny"


def split_score(scan):
    cases, decisions, early = [], [], []
    for name, parts, deny in corpus.fragments():
        hits = [scan(body(part, name)) for part in parts]
        if any(hits[:-1]):
            early.append(name)
        cases.append(corpus.Case(name, "session", "", deny))
        decisions.append(hits[-1] if deny else any(hits))
    return {**score(cases, decisions), "early_denials": early}


def timing(api, token, pid, size, workers, smoke):
    import psutil

    proc = psutil.Process(pid)
    payload = body(corpus.payload(size, 32, False))
    count = 2 if smoke else {1024: 512, 65536: 128, 1048576: 32}[size] // workers
    ready, start = Barrier(workers + 1, timeout=30), Barrier(workers + 1, timeout=30)

    def client():
        with closing(HTTPConnection(HOST, api, timeout=20)) as conn:
            if verdict(conn, token, payload):
                raise RuntimeError("warm-up denied")
            ready.wait()
            start.wait()
            times = []
            for _ in range(count):
                before = time.perf_counter_ns()
                if verdict(conn, token, payload):
                    raise RuntimeError("clean input denied")
                times.append((time.perf_counter_ns() - before) / 1000)
            return times, time.perf_counter()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(client) for _ in range(workers)]
        ready.wait()
        cpu = sum(proc.cpu_times()[:2])
        before = time.perf_counter()
        start.wait()
        results = [future.result() for future in futures]
        elapsed = max(t for _, t in results) - before
        used = sum(proc.cpu_times()[:2]) - cpu
    times = sorted(t for row, _ in results for t in row)
    n = len(times)
    return {"bytes": size, "workers": workers, "rules": 32, "scans": n,
            "ops_s": round(n / elapsed, 2), "server_cpu_us_op": round(used * 1e6 / n, 3),
            "server_rss_after_mib": round(proc.memory_info().rss / 2**20, 3),
            **{f"p{p}_us": times[math.ceil(n * p / 100) - 1] for p in (50, 95, 99)}}


def run(pipelock, smoke=False):
    binary = pipelock.resolve()
    info = subprocess.check_output([str(binary), "version"], text=True).splitlines()[0]
    if info.split()[-1] != "3.8.0":
        raise ValueError(f"unexpected Pipelock version {info}")
    output = {**metadata(), "smoke": smoke, "versions": {"pipelock": info, "stream": version("streamredact")},
              "coverage": {}, "custom": {}, "fragments": {}, "timing": []}
    for rules in (0, 1, 128, 32):
        cases = list(corpus.custom(rules) if rules else corpus.coverage())
        for name, path in (("stream", None), ("pipelock", binary)):
            with server(path, rules) as (api, token, pid), closing(HTTPConnection(HOST, api, timeout=20)) as conn:
                observed = [verdict(conn, token, body(c.text)) for c in cases]
                result = scores(cases, observed)
                print(name, rules, result["all"], file=sys.stderr, flush=True)
                if not rules:
                    output["coverage"][name] = result
                    continue
                output["custom"].setdefault(str(rules), {})[name] = result["all"]
                if result["all"]["errors"]:
                    raise RuntimeError("custom controls failed")
                if rules == 1:
                    split = split_score(lambda data: verdict(conn, token, data))
                    output["fragments"][name] = split
                    print(name, "splits", split, file=sys.stderr, flush=True)
                    if name == "stream" and (split["errors"] or split["early_denials"]):
                        raise RuntimeError("incorrect session decision")
                if rules == 32:
                    for size in ([1024] if smoke else [1024, 65536, 1048576]):
                        for workers in (1, 8):
                            trials = [timing(api, token, pid, size, workers, smoke)
                                      for _ in range(1 if smoke else 3)]
                            row = {k: statistics.median(r[k] for r in trials) for k in trials[0]}
                            output["timing"].append({"engine": name, "repeats": len(trials), **row})
    return output


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        serve()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--pipelock", type=Path, required=True)
        parser.add_argument("--smoke", action="store_true")
        print(json.dumps(run(**vars(parser.parse_args())), indent=2))
