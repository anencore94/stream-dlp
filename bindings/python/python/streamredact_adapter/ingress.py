"""Inspect UTF-8 Chat Completions request bytes before admitting a request to an ASGI app."""

import asyncio
from contextlib import ExitStack
import json
from tempfile import SpooledTemporaryFile
from threading import BoundedSemaphore

from ._chat_policy import inspect_messages
from .agent import AgentPolicy, _load_json


_REPLAY_CHUNK = 64 * 1024
_WRITE_BATCH = 64 * 1024
_ROUTES = {"/v1/chat/completions", "/chat/completions"}


async def _file_call(on_disk, operation, *args):
    if not on_disk:
        return operation(*args)
    # The temporary file belongs to this request. Finish the worker's operation
    # before unwinding the context that closes it on cancellation.
    worker = asyncio.create_task(asyncio.to_thread(operation, *args))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError as cancelled:
        # A timeout and a client disconnect can cancel the same task twice.
        # Keep the worker shielded until the request can safely close its file.
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
        if not worker.cancelled():
            worker.exception()
        raise cancelled


async def _reject(send, detail, status=400):
    body = json.dumps({"error": {"message": detail}}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def _declared_over_limit(headers, limit):
    # Only use a consistent decimal Content-Length for early rejection. Every
    # receive event is counted independently, including chunked uploads.
    declared = None
    for name, value in headers:
        if name.lower() == b"transfer-encoding":
            return False
        if name.lower() != b"content-length":
            continue
        for item in value.split(b","):
            item = item.strip(b" \t")
            if not item.isdigit():
                return False
            normalized = item.lstrip(b"0") or b"0"
            if declared is not None and normalized != declared:
                return False
            declared = normalized

    size = 0
    for digit in declared or b"":
        size = size * 10 + digit - ord("0")
        if size > limit:
            return True
    return False


def _inspect_parsed(held, scanner, rewrite, max_body_bytes):
    held.seek(0)
    agent = isinstance(scanner, AgentPolicy)
    decode = _load_json if agent else json.loads
    try:
        data = decode(held.read().decode("utf-8"))
    except (ValueError, RecursionError):
        return "unsupported", None
    if not isinstance(data, dict):
        return "unsupported", None
    body = None
    if rewrite is not None:
        data = rewrite(data)
        if not isinstance(data, dict):
            raise TypeError("rewrite must return a Chat Completions object")
        # Inspect the exact serialized snapshot we will forward, even if the
        # caller retains a reference to its mutable dictionary.
        try:
            body = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except ValueError:
            # Includes lone surrogates and non-finite JSON numbers.
            return "unsupported", None
        if max_body_bytes is not None and len(body) > max_body_bytes:
            return "too_large", None
    try:
        if body is not None:
            data = decode(body.decode("utf-8"))
        matched = scanner.inspect(data) if agent else inspect_messages(data, scanner)
        if matched:
            return "match", None
    except (ValueError, RecursionError):
        return "unsupported", None
    return "allow", body


class ChatDlpIngress:
    """Hold each Chat Completions body until its decoded messages have a final verdict.

    An optional synchronous rewrite takes and returns a JSON object. The final
    inspection covers the replacement. Other ASGI routes pass to the app.
    max_body_bytes limits both the incoming wire body and the serialized
    replacement (HTTP 413). max_in_flight limits concurrent inspections on
    this instance until final body delivery or request exit (HTTP 429 on
    admission). Both accept a positive integer or None for no limit.
    """

    def __init__(self, app, scanner, *, spool_memory_bytes=1024 * 1024, rewrite=None,
                 max_body_bytes=None, max_in_flight=None):
        if isinstance(spool_memory_bytes, bool) or not isinstance(spool_memory_bytes, int) or spool_memory_bytes < 1:
            raise ValueError("spool_memory_bytes must be a positive integer")
        for name, value in (("max_body_bytes", max_body_bytes), ("max_in_flight", max_in_flight)):
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 1):
                raise ValueError(f"{name} must be a positive integer or None")
        self.max_body_bytes = max_body_bytes
        self._slots = BoundedSemaphore(max_in_flight) if max_in_flight is not None else None
        self.app = app
        self.scanner = scanner
        self.spool_memory_bytes = spool_memory_bytes
        self.rewrite = rewrite

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] not in _ROUTES or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        headers = scope.get("headers", ())
        if any(k.lower() == b"content-encoding" and v.strip().lower() != b"identity" for k, v in headers):
            return await _reject(send, "Unsupported DLP content encoding", 415)

        if self.max_body_bytes is not None and _declared_over_limit(headers, self.max_body_bytes):
            return await _reject(send, "DLP request body too large", 413)
        with ExitStack() as resources:
            if self._slots is not None:
                if not self._slots.acquire(blocking=False):
                    return await _reject(send, "DLP inspection capacity reached", 429)
                resources.callback(self._slots.release)
            held = resources.enter_context(SpooledTemporaryFile(max_size=self.spool_memory_bytes))
            rejection = await self._inspect(scope, receive, send, held, resources.close)
        if rejection is not None:
            await _reject(send, *rejection)

    async def _inspect(self, scope, receive, send, held, release):
        # Agent policies also inspect schema, decoded tool arguments and local
        # code references. The plain-text decoder cannot issue that verdict.
        decoder = None if isinstance(self.scanner, AgentPolicy) else self.scanner.chat_stream()
        total = 0
        on_disk = False
        pending = bytearray()
        batch_size = min(_WRITE_BATCH, self.spool_memory_bytes)
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return
            if event["type"] != "http.request":
                raise RuntimeError("expected an ASGI request body event")
            chunk = event.get("body", b"")
            total += len(chunk)
            if self.max_body_bytes is not None and total > self.max_body_bytes:
                return "DLP request body too large", 413
            if not on_disk and total > self.spool_memory_bytes:
                # Roll before writing so that a large receive event cannot
                # transiently grow the in-memory spool past the threshold.
                await _file_call(True, held.rollover)
                on_disk = True
            if decoder is not None:
                decoder.push(chunk)
            if on_disk:
                # Keep small network fragments out of the thread pool until a
                # batch is full. Large receive events go straight to the file.
                if pending and len(pending) + len(chunk) > batch_size:
                    await _file_call(True, held.write, pending)
                    pending.clear()
                if len(chunk) >= batch_size:
                    await _file_call(True, held.write, chunk)
                else:
                    pending.extend(chunk)
            else:
                held.write(chunk)
            more = event.get("more_body", False)
            del event, chunk
            if not more:
                break

        verdict = decoder.finish() if decoder is not None else "defer"
        if pending:
            await _file_call(True, held.write, pending)
            pending.clear()
        replacement = None
        if verdict == "defer" or self.rewrite is not None:
            verdict, replacement = await _file_call(
                on_disk, _inspect_parsed, held, self.scanner, self.rewrite, self.max_body_bytes)
        if verdict == "too_large":
            return "DLP request body too large", 413
        if verdict != "allow":
            reason = "Request matched DLP policy" if verdict == "match" else "Unsupported DLP input"
            return reason, 400

        if replacement is None:
            await _file_call(on_disk, held.seek, 0)
        else:
            # Replay exactly the inspected replacement, with its own HTTP length.
            held.close()
            total = len(replacement)
            headers = [(k, v) for k, v in scope.get("headers", ())
                       if k.lower() not in {b"content-length", b"transfer-encoding"}]
            scope = {**scope, "headers": [*headers, (b"content-length", str(total).encode())]}

        sent = 0
        replay_done = False

        async def replay():
            nonlocal sent, replay_done, replacement
            if replay_done:
                return await receive()
            if replacement is None:
                part = await _file_call(on_disk, held.read, min(_REPLAY_CHUNK, total - sent))
                if not part and sent < total:
                    raise OSError("unexpected end of held request")
            else:
                part = replacement[sent:sent + _REPLAY_CHUNK]
            sent += len(part)
            replay_done = sent == total
            if replay_done:
                replacement = None
                release()
            return {"type": "http.request", "body": part, "more_body": not replay_done}

        await self.app(scope, replay, send)
