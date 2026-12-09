"""Inspect one text completion before releasing any part of it to the caller."""

import json
import time
import uuid

from .agent import _load_json
from .model import _Rejected


def _require(condition):
    if not condition:
        raise ValueError("unsupported completion")


def _wire(model, text, reason, usage, streaming):
    # Rebuild the envelope. An id, extension or extra provider field could itself
    # contain uninspected text. Keep only the three numeric token counters.
    common = {"id": "chatcmpl-" + uuid.uuid4().hex, "model": model, "created": int(time.time())}
    message = {"role": "assistant", "content": text}
    if not streaming:
        choice = {"index": 0, "message": message, "finish_reason": reason}
        return json.dumps({**common, "object": "chat.completion", "choices": [choice], **usage},
                          ensure_ascii=False).encode()

    def event(choices, **extra):
        payload = {**common, "object": "chat.completion.chunk", "choices": choices, **extra}
        return b"data: " + json.dumps(payload, ensure_ascii=False).encode() + b"\n\n"

    return (event([{"index": 0, "delta": message, "finish_reason": None}])
            + event([{"index": 0, "delta": {}, "finish_reason": reason}])
            + (event([], **usage) if usage else b"") + b"data: [DONE]\n\n")


async def _records(response, streaming, limit):
    """Accept JSON or one data line per SSE event, with LF or CRLF framing."""
    buffer = bytearray()
    total = start = 0
    pending = None
    async for raw in response.aiter_raw():
        total += len(raw)
        _require(total <= limit)
        buffer.extend(raw)
        if not streaming:
            continue
        offset = 0
        while (end := buffer.find(b"\n", start)) != -1:
            line = bytes(buffer[offset:end]).removesuffix(b"\r")
            start = offset = end + 1
            _require(b"\r" not in line)
            if not line:
                if pending is not None:
                    yield pending
                    pending = None
            elif not line.startswith(b":"):
                _require(line.startswith(b"data:") and pending is None)
                pending = line[5:].strip(b" \t")
        del buffer[:offset]
        start = len(buffer)
    if streaming:
        _require(not buffer and pending is None)
    else:
        yield bytes(buffer)


async def inspect_completion(response, *, policy, model, streaming, limit, quality):
    """Return safe bytes, or None only for a complete, privacy-safe quality miss."""
    parts = []
    scan = policy.scanner.scan()
    reason = None
    done = False
    usage = {}
    count = 0
    try:
        async for record in _records(response, streaming, limit):
            count += 1
            _require(count <= 16384 and not done)
            if streaming and record == b"[DONE]":
                _require(reason is not None)
                done = True
                continue
            payload = _load_json(record.decode())
            _require(isinstance(payload, dict) and isinstance(payload.get("choices"), list))
            choices = payload["choices"]
            if payload.get("usage") is not None:
                counters = payload["usage"]
                _require(isinstance(counters, dict) and not usage)
                keys = ("prompt_tokens", "completion_tokens", "total_tokens")
                _require(all(type(counters.get(k)) is int and 0 <= counters[k] < 2**63 for k in keys))
                usage = {"usage": {k: counters[k] for k in keys}}
            if not choices:
                _require(streaming and reason is not None and payload.get("usage") is not None)
                continue
            _require(reason is None and len(choices) == 1 and isinstance(choices[0], dict))
            choice = choices[0]
            _require(type(choice.get("index")) is int and choice["index"] == 0)
            item = choice.get("delta" if streaming else "message")
            _require(isinstance(item, dict) and item.get("role", "assistant" if streaming else None) == "assistant")
            _require(all(k in ("role", "content") or value is None for k, value in item.items()))
            part = item.get("content")
            if part is not None:
                _require(isinstance(part, str))
                if scan.push(part.encode()) is not None:
                    raise _Rejected("Response denied by policy", 403)
                parts.append(part)
            reason = choice.get("finish_reason")
            _require(reason in (None, "stop", "length"))
        _require(parts and reason is not None and done == streaming)
        text = "".join(parts)
        # Whole-field inspection also covers normalization, code fingerprints
        # and JSON-escaped strings inside assistant text.
        if scan.finish() is not None or policy.inspect_tool_result(text):
            raise _Rejected("Response denied by policy", 403)
        if quality is not None and quality.scan_chunks([text.encode()]) is not None:
            return None
        return _wire(model, text, reason, usage, streaming)
    except (ValueError, RecursionError):
        raise _Rejected("Invalid or oversized gateway response", 502) from None
