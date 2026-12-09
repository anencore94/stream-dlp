"""Run a dedicated, authenticated Chat Completions endpoint in front of an LLM gateway."""

import argparse
import asyncio
import hmac
import math
import os
from threading import BoundedSemaphore
from urllib.parse import urlsplit

from .ingress import _reject
from .model import ChatModelGuard
from .rules import load_agent_policy


class _UploadTimeout(Exception):
    """The HTTP body did not finish before the admission deadline."""


def _endpoint(origin):
    if not isinstance(origin, str) or any(c in origin for c in "@?#%\\") or not origin.isascii():
        raise ValueError("expected a gateway origin")
    if any(ord(c) <= 32 or ord(c) == 127 for c in origin):
        raise ValueError("invalid gateway origin")
    parsed = urlsplit(origin)
    if not parsed.hostname or parsed.path not in ("", "/") or parsed.port == 0:
        raise ValueError("use the gateway origin without a path")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1", "localhost"}
    ):
        raise ValueError("use HTTPS outside loopback")
    return origin.rstrip("/") + "/v1/chat/completions"


def _valid_token(value):
    return isinstance(value, str) and value.isascii() and value.isprintable() and value and " " not in value


def create_gateway(policy, *, gateway, base_url, model, token, client_token,
                   max_body_bytes=4 * 1024 * 1024, max_in_flight=8, upload_timeout=30.0):
    """Build an ASGI service for one fixed model and one gateway credential."""
    import httpx

    if gateway not in ("bifrost", "litellm"):
        raise ValueError("expected bifrost or litellm")
    if not _valid_token(token) or not _valid_token(client_token) or token == client_token:
        raise ValueError("configure distinct nonempty gateway and client credentials")
    if type(upload_timeout) not in (int, float) or not math.isfinite(upload_timeout) or upload_timeout <= 0:
        raise ValueError("upload_timeout must be positive and finite")
    url = _endpoint(base_url)
    client_auth = b"Bearer " + client_token.encode("ascii")
    auth = {"x-bf-vk": token} if gateway == "bifrost" else {"authorization": "Bearer " + token}

    async def forward(body, send):
        # A transport has no cookie jar, redirect handling or environment proxy.
        request = httpx.Request(
            "POST", url, content=body, headers={**auth, "content-type": "application/json",
                                               "accept-encoding": "identity"},
            extensions={"timeout": httpx.Timeout(120, connect=5, pool=5).as_dict()},
        )
        try:
            response = await transport.handle_async_request(request)
        except httpx.TimeoutException:
            return await _reject(send, "Gateway timeout", 504)
        except httpx.HTTPError:
            return await _reject(send, "Gateway unavailable", 502)
        try:
            # Never relay location, cookies, diagnostics or arbitrary response headers.
            media = response.headers.get("content-type", "").partition(";")[0].strip().lower()
            if response.status_code != 200:
                status = response.status_code if 400 <= response.status_code < 500 else 502
                return await _reject(send, "Gateway rejected the request", status)
            if (media not in ("application/json", "text/event-stream")
                    or response.headers.get("content-encoding", "identity").lower() != "identity"):
                return await _reject(send, "Unsupported gateway response", 502)
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", media.encode()), (b"cache-control", b"no-store")]})
            async for chunk in response.aiter_raw():
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b""})
        finally:
            await response.aclose()

    async def admitted(scope, receive, send):
        parts = []
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return
            parts.append(event["body"])
            if not event.get("more_body"):
                break
        # The guard has reached its final verdict. Recompute the upstream length
        # from verified bytes and cancel any pending SSE read on client disconnect.
        sending = asyncio.create_task(forward(b"".join(parts), send))
        parts.clear()
        disconnected = asyncio.create_task(receive())
        try:
            done, _ = await asyncio.wait((sending, disconnected), return_when=asyncio.FIRST_COMPLETED)
            if sending in done:
                await sending
        finally:
            for task in (sending, disconnected):
                task.cancel()
            await asyncio.gather(sending, disconnected, return_exceptions=True)

    guard = ChatModelGuard(admitted, policy, model=model, max_body_bytes=max_body_bytes,
                           max_in_flight=max_in_flight)
    slots = BoundedSemaphore(max_in_flight)
    transport = httpx.AsyncHTTPTransport(trust_env=False, limits=httpx.Limits(max_connections=max_in_flight))

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            await receive()
            await send({"type": "lifespan.startup.complete"})
            await receive()
            await transport.aclose()
            return await send({"type": "lifespan.shutdown.complete"})
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        credentials = [v for k, v in scope.get("headers", ()) if k.lower() == b"authorization"]
        if len(credentials) != 1 or not hmac.compare_digest(credentials[0], client_auth):
            return await _reject(send, "Authentication required", 401)
        if not slots.acquire(blocking=False):
            return await _reject(send, "Gateway capacity reached", 429)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + upload_timeout
        complete = False

        async def read():
            nonlocal complete
            if complete:
                return await receive()  # Only the disconnect watcher remains during SSE.
            try:
                event = await asyncio.wait_for(receive(), deadline - loop.time())
            except asyncio.TimeoutError:
                raise _UploadTimeout from None
            complete = not event.get("more_body")
            return event

        try:
            await guard(scope, read, send)
        except _UploadTimeout:
            return await _reject(send, "Upload timeout", 408)
        finally:
            slots.release()

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway", choices=("litellm", "bifrost"), required=True)
    parser.add_argument("--base-url", required=True, help="Upstream origin without /v1")
    parser.add_argument("--model", required=True)
    parser.add_argument("--policy", required=True, help="Path to a local JSON rule file")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8787, type=int)
    parser.add_argument("--max-body-bytes", default=4 * 1024 * 1024, type=int)
    parser.add_argument("--upload-timeout", type=float, default=30.0, help="Upload deadline in seconds")
    parser.add_argument("--max-in-flight", default=8, type=int)
    args = vars(parser.parse_args())
    try:
        import uvicorn

        host, port = args.pop("host"), args.pop("port")
        policy = load_agent_policy(args.pop("policy"))
        app = create_gateway(policy, token=os.getenv("STREAM_DLP_UPSTREAM_TOKEN"),
                             client_token=os.getenv("STREAM_DLP_CLIENT_TOKEN"), **args)
    except ImportError:
        parser.error("install stream-dlp with the gateway extra")
    except ValueError as exc:
        parser.error(str(exc))
    uvicorn.run(app, host=host, port=port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
