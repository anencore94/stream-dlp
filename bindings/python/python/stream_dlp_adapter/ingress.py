"""Inspect UTF-8 Chat Completions request bytes before admitting a request to an ASGI app."""

import asyncio
import json
from tempfile import SpooledTemporaryFile

from ._chat_policy import inspect_messages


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
    except asyncio.CancelledError:
        try:
            await worker
        finally:
            raise


async def _reject(send, detail, status=400):
    body = json.dumps({"error": {"message": detail}}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def _inspect_parsed(held, scanner, rewrite):
    held.seek(0)
    try:
        data = json.loads(held.read().decode("utf-8"))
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
        body = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        data = json.loads(body)
    try:
        if inspect_messages(data, scanner):
            return "match", None
    except (ValueError, UnicodeError):
        return "unsupported", None
    return "allow", body


class ChatDlpIngress:
    """Hold each Chat Completions body until its decoded messages have a final verdict.

    An optional synchronous rewrite takes and returns a JSON object. The final
    inspection covers the replacement. Other ASGI routes pass to the app.
    """

    def __init__(self, app, scanner, *, spool_memory_bytes=1024 * 1024, rewrite=None):
        if spool_memory_bytes <= 0:
            raise ValueError("spool_memory_bytes must be positive")
        self.app = app
        self.scanner = scanner
        self.spool_memory_bytes = spool_memory_bytes
        self.rewrite = rewrite

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] not in _ROUTES or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        if any(k.lower() == b"content-encoding" and v.strip().lower() != b"identity"
               for k, v in scope.get("headers", ())):
            return await _reject(send, "Unsupported DLP content encoding", 415)

        decoder = self.scanner.chat_stream()
        total = 0
        on_disk = False
        pending = bytearray()
        batch_size = min(_WRITE_BATCH, self.spool_memory_bytes)
        with SpooledTemporaryFile(max_size=self.spool_memory_bytes) as held:
            while True:
                event = await receive()
                if event["type"] == "http.disconnect":
                    return
                if event["type"] != "http.request":
                    raise RuntimeError("expected an ASGI request body event")
                chunk = event.get("body", b"")
                total += len(chunk)
                if not on_disk and total > self.spool_memory_bytes:
                    # Roll before writing so that a large receive event cannot
                    # transiently grow the in-memory spool past the threshold.
                    await _file_call(True, held.rollover)
                    on_disk = True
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

            verdict = decoder.finish()
            if pending:
                await _file_call(True, held.write, pending)
                pending.clear()
            replacement = None
            if verdict == "defer" or self.rewrite is not None:
                verdict, replacement = await _file_call(on_disk, _inspect_parsed, held, self.scanner, self.rewrite)
            if verdict != "allow":
                reason = "Request matched DLP policy" if verdict == "match" else "Unsupported DLP input"
                return await _reject(send, reason)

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
                    held.close()
                    replacement = None
                return {"type": "http.request", "body": part, "more_body": not replay_done}

            return await self.app(scope, replay, send)
