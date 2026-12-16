"""Verify the installed wheel and LiteLLM adapter against a loopback mock."""
import argparse
from http.server import ThreadingHTTPServer
from importlib.metadata import version
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import yaml

from verify import MASTER_KEY, Mock, calls, request


def verify_pypi_origin(report_path):
    installed = version("streamredact")
    with report_path.open() as f:
        entries = json.load(f)["install"]
    package, = (p for p in entries if p["metadata"]["name"] == "streamredact")
    if package["metadata"]["version"] != installed or package["is_direct"]:
        raise RuntimeError("expected a fresh installation of the release by package name")
    with urlopen(f"https://pypi.org/pypi/streamredact/{installed}/json", timeout=20) as response:
        files = json.load(response)["urls"]
    download = package["download_info"]
    sha256 = download["archive_info"]["hashes"]["sha256"]
    if not any(f["url"] == download["url"] and f["digests"]["sha256"] == sha256 for f in files):
        raise RuntimeError("pip's download URL or SHA-256 disagrees with the PyPI release")
    print(f"Verified PyPI download {download['url']} (SHA-256 {sha256})")


def assert_installed():
    from streamredact_adapter import litellm as adapter
    from streamredact_native import Scanner, streamredact_native
    import litellm

    for module in (adapter, streamredact_native, litellm):
        path = Path(module.__file__).resolve()
        if not path.is_relative_to(Path(sys.prefix).resolve()):
            raise RuntimeError(f"outside the test environment: {path}")
    scanner = Scanner([r"\bWHEEL-[0-9]{6}\b"], [])
    if scanner.scan_chunks([b"Wheel-", b"123456"]) != (0, 0, 12):
        raise RuntimeError("installed binding produced the wrong span")
    print(f"streamredact {version('streamredact')}, LiteLLM {version('litellm')}, Python {sys.version.split()[0]}")


def make_config(path, mock_port):
    fixture = Path(__file__).with_name("litellm.example.yaml")
    config = yaml.safe_load(fixture.read_text())
    params = config["model_list"][0]["litellm_params"]
    params.update(api_base=f"http://127.0.0.1:{mock_port}/v1", api_key="loopback-test")
    guardrail = config["guardrails"][0]["litellm_params"]
    guardrail.update(dlp_patterns=[r"\bWHEEL-[0-9]{6}\b"], dlp_proximity=[["origin", "target", 10]])
    path.write_text(yaml.safe_dump(config))


def check_requests(port):
    def message(content):
        return {"messages": [{"role": "user", "content": content}]}

    cases = [
        ("clean text", message("ordinary request"), 200, ""),
        ("configured regex", message("wheel-123456"), 400, "Request matched DLP policy"),
        ("configured proximity", message("origin to target"), 400, "Request matched DLP policy"),
        ("multipart content", message([{"type": "text", "text": "ordinary request"}]), 400, "Unsupported DLP input"),
        (
            "tools",
            message("ordinary request") | {"tools": [{"type": "function", "function": {"name": "lookup"}}]},
            400,
            "Unsupported DLP input",
        ),
        (
            "response schema",
            message("ordinary request") | {"response_format": {
                "type": "json_schema", "json_schema": {"name": "result", "schema": {"type": "object"}}
            }},
            400,
            "Unsupported DLP input",
        ),
    ]
    for label, body, expected_status, reason in cases:
        posts_before = len(calls)
        req = Request(f"http://127.0.0.1:{port}/v1/chat/completions",
                      json.dumps({"model": "demo", **body}).encode(), headers={
                          "Content-Type": "application/json", "Authorization": f"Bearer {MASTER_KEY}"
                      })
        try:
            response = urlopen(req, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            status, result = response.status, response.read()
        posts = len(calls) - posts_before
        if (status, posts) != (expected_status, int(expected_status == 200)) or reason.encode() not in result:
            raise RuntimeError(f"{label}: wrong result, {status=}, {posts=}, response: {result!r}")
        print(f"{label}: HTTP {status}, mock provider POSTs {posts}")


def verify():
    assert_installed()
    with TemporaryDirectory(prefix="streamredact-wheel-test-") as directory, \
         ThreadingHTTPServer(("127.0.0.1", 0), Mock) as mock:
        fixture = Path(directory)
        config = fixture / "config.yaml"
        make_config(config, mock.server_port)
        provider_thread = threading.Thread(target=mock.serve_forever, daemon=True)
        provider_thread.start()
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env = {
                "PATH": os.environ["PATH"], "HOME": os.environ["HOME"],
                "LITELLM_MASTER_KEY": MASTER_KEY, "LITELLM_LOCAL_MODEL_COST_MAP": "True",
                "LITELLM_TELEMETRY": "False",
            }
            command = [sys.executable, "-m", "litellm.proxy.proxy_cli",
                       "--config", str(config), "--host", "127.0.0.1", "--port", str(port)]
            with (fixture / "proxy.log").open("w+") as log:
                proxy = subprocess.Popen(command, cwd=fixture, env=env, stdout=log, stderr=log)
                try:
                    for _ in range(160):
                        if proxy.poll() is not None:
                            raise RuntimeError("proxy exited before readiness")
                        try:
                            if request(port, "/health/liveliness")[0] == 200:
                                break
                        except (OSError, ValueError):
                            pass
                        time.sleep(.25)
                    else:
                        raise RuntimeError("proxy did not become ready")
                    check_requests(port)
                except Exception:
                    log.seek(0)
                    print(log.read()[-7000:], file=sys.stderr)
                    raise
                finally:
                    proxy.terminate()
                    try:
                        proxy.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proxy.kill()
                        proxy.wait()
        finally:
            mock.shutdown()
            provider_thread.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pip-report", type=Path, help="verify the PyPI source using pip install --report output")
    args = parser.parse_args()
    if args.pip_report:
        verify_pypi_origin(args.pip_report)
    verify()
