from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import urllib.request

import psutil

from load import ROOT, exercise, payload, policy

sys.path.insert(0, str(ROOT / "integration"))
from verify import MASTER_KEY, Mock, calls, request


def measure_proxy(enabled, size, rules, gap, dense, concurrency, seconds):
    with ThreadingHTTPServer(("127.0.0.1", 0), Mock) as mock, TemporaryDirectory() as temp:
        server = threading.Thread(target=mock.serve_forever, daemon=True)
        server.start()
        try:
            return run(enabled, size, rules, gap, dense, concurrency, seconds, mock, Path(temp))
        finally:
            mock.shutdown()
            server.join()


def run(enabled, size, rules, gap, dense, concurrency, seconds, mock, temp):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = temp / "config.yaml"
    config.write_text(f"""model_list:
  - model_name: demo
    litellm_params:
      model: openai/gpt-4o-mini
      api_base: http://127.0.0.1:{mock.server_port}/v1
      api_key: mock-only
litellm_settings:
  telemetry: false
""")
    if enabled:
        patterns, pairs = policy(rules, gap)
        (temp / "bench_adapter.py").write_text(f"""from guardrail import StreamRedact, inspect_messages
from streamredact_native import Scanner

scanner = Scanner({patterns!r}, {pairs!r})

class BenchDlp(StreamRedact):
    def inspect(self, data):
        return inspect_messages(data, scanner)
""")
        with config.open("a") as file:
            file.write("""guardrails:
  - guardrail_name: streamredact-benchmark
    litellm_params:
      guardrail: bench_adapter.BenchDlp
      mode: pre_call
      default_on: true
""")
    env = {key: os.environ[key] for key in ("PATH", "HOME")}
    env.update(PYTHONPATH=os.pathsep.join((str(ROOT / "integration"), str(ROOT), os.environ.get("PYTHONPATH", ""))),
               LITELLM_MASTER_KEY=MASTER_KEY, LITELLM_LOCAL_MODEL_COST_MAP="True",
               LITELLM_RUST_FIRST="0", LITELLM_TELEMETRY="False")
    cmd = [sys.executable, "-m", "litellm.proxy.proxy_cli", "--config", str(config),
           "--host", "127.0.0.1", "--port", str(port), "--num_workers", "1"]
    log_path = temp / "proxy.log"
    with log_path.open("w") as log, subprocess.Popen(cmd, env=env, stdout=log, stderr=log) as child:
        try:
            for _ in range(160):
                if child.poll() is not None:
                    raise RuntimeError("proxy exited before readiness")
                try:
                    if request(port, "/health/liveliness")[0] == 200:
                        break
                except (OSError, ValueError):
                    time.sleep(.25)
            else:
                raise RuntimeError("proxy readiness timed out")

            before = len(calls)
            status, _ = request(port, "/v1/chat/completions", "demo000-123456")
            if (status, len(calls) - before) != ((400, 0) if enabled else (200, 1)):
                raise RuntimeError("guardrail control request disagrees with configuration")
            data = json.dumps({"model": "demo", "messages": [
                {"role": "user", "content": payload(size, dense).decode("ascii")}
            ]}).encode()
            url = f"http://127.0.0.1:{port}/v1/chat/completions"
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {MASTER_KEY}"}

            def send():
                with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=30) as response:
                    if response.status != 200:
                        raise RuntimeError(f"unexpected HTTP status {response.status}")
                    response.read()

            return exercise(send, concurrency, seconds, psutil.Process(child.pid))
        except Exception:
            print(log_path.read_text()[-7000:], file=sys.stderr)
            raise
        finally:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
