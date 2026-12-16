from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

PROOF = Path(__file__).parent
calls = []
MASTER_KEY = "sk-" + secrets.token_hex(32)

class Mock(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        calls.append(self.path)
        payload = json.dumps({
            "id": "chatcmpl-mock", "object": "chat.completion", "created": 1, "model": "gpt-4o-mini",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "mock reply"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

def request(port, path, text=None):
    data = None if text is None else json.dumps({
        "model": "demo", "messages": [{"role": "user", "content": text}],
    }).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, headers={"Content-Type": "application/json", "Authorization": f"Bearer {MASTER_KEY}"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def measure(fn, iterations=1000):
    samples = []
    for _ in range(9):
        start = time.perf_counter_ns()
        for _ in range(iterations):
            fn()
        samples.append((time.perf_counter_ns() - start) / iterations)
    return round(median(samples))


def check_binding():
    from guardrail import inspect_messages
    from streamredact_native import Scanner

    patterns = [r"\bDEMO-[0-9]{6}\b"]
    proximity = [("account", "transfer", 12)]
    scanner = Scanner(patterns, proximity)
    reference = Scanner(patterns, proximity, reference=True)
    for text, hit in [
        (b"DEMO-123456!", (0, 0, 11)),
        (b"account / transfer", (1, 0, 18)),
        (b"DEMO-123456x", None),
        (b"x" * 16380 + b" account / transfer", (1, 16381, 16399)),
    ]:
        for split in range(len(text) + 1):
            chunks = [text[:split], text[split:]]
            assert scanner.scan_chunks(chunks) == reference.scan_chunks(chunks) == hit
        assert scanner.scan_chunks([bytes([byte]) for byte in text]) == hit
    print("PyO3 split parity passed", flush=True)
    for size in (1024, 65536):
        text = b"ordinary" * (size // 8)
        for width in dict.fromkeys((size, 1024)):
            chunks = [text[i:i + width] for i in range(0, size, width)]
            print(f"pyo3,{size},{width},{measure(lambda: scanner.scan_chunks(chunks))}", flush=True)
        data = {"messages": [{"role": "user", "content": text.decode()}]}
        print(f"adapter,{size},{size},{measure(lambda: inspect_messages(data))}", flush=True)


def run(enabled, mock):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    settings = f"""model_list:
  - model_name: demo
    litellm_params:
      model: openai/gpt-4o-mini
      api_base: http://127.0.0.1:{mock.server_port}/v1
      api_key: mock-only
litellm_settings:
  telemetry: false
"""
    if enabled:
        settings += """guardrails:
  - guardrail_name: streamredact
    litellm_params:
      guardrail: guardrail.StreamRedact
      mode: pre_call
      default_on: true
"""
    with TemporaryDirectory(prefix="streamredact-") as tempdir:
        config = Path(tempdir) / "config.yaml"
        config.write_text(settings)
        (Path(tempdir) / "guardrail.py").write_text((PROOF / "guardrail.py").read_text())
        env = {
            "PATH": os.environ["PATH"], "HOME": os.environ["HOME"],
            "PYTHONPATH": os.environ["PYTHONPATH"], "LITELLM_MASTER_KEY": MASTER_KEY,
            "LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_RUST_FIRST": "0",
            "LITELLM_TELEMETRY": "False",
        }
        cmd = [sys.executable, "-m", "litellm.proxy.proxy_cli", "--config", str(config),
               "--host", "127.0.0.1", "--port", str(port)]
        log_path = Path(tempdir) / "proxy.log"
        with log_path.open("w") as log, subprocess.Popen(cmd, env=env, stdout=log, stderr=log) as proxy:
            try:
                for _ in range(160):
                    if proxy.poll() is not None:
                        raise RuntimeError("proxy exited")
                    try:
                        if request(port, "/health/liveliness")[0] == 200:
                            break
                    except (OSError, ValueError):
                        time.sleep(0.25)
                else:
                    raise RuntimeError("proxy startup timeout")
                if enabled:
                    for value, expected in [("demo-123456", 400), ("account / transfer", 400),
                                            ("account and many words before transfer", 200)]:
                        before = len(calls)
                        status, body = request(port, "/v1/chat/completions", value)
                        delta = len(calls) - before
                        assert (status, delta) == (expected, int(expected == 200)), (status, delta, body)
                        print(f"live {value!r}: status={status}, mock POSTs={delta}", flush=True)
                else:
                    before = len(calls)
                    assert request(port, "/v1/chat/completions", "demo-123456")[0] == 200
                    assert len(calls) - before == 1
                for size in [1024, 65536]:
                    text = "ordinary" * (size // 8)
                    def send():
                        assert request(port, "/v1/chat/completions", text)[0] == 200
                    send()
                    elapsed = measure(send, iterations=12)
                    print(f"http_{'on' if enabled else 'off'},{size},{size},{elapsed}", flush=True)
            except Exception:
                print(log_path.read_text()[-7000:], file=sys.stderr)
                raise
            finally:
                proxy.terminate()
                try:
                    proxy.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proxy.kill()
                    proxy.wait()


if __name__ == "__main__":
    check_binding()
    if "--live" in sys.argv:
        with ThreadingHTTPServer(("127.0.0.1", 0), Mock) as mock:
            threading.Thread(target=mock.serve_forever, daemon=True).start()
            try:
                for enabled in (False, True):
                    run(enabled, mock)
            finally:
                mock.shutdown()
