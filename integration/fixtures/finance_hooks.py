"""Synthetic Korean translation service. Only the request guard runs inside Stream DLP."""
import asyncio
import re
import time
import unicodedata

import httpx
from stream_dlp_adapter.agent import AgentPolicy
from stream_dlp_adapter.gateway import create_gateway
from stream_dlp_native import Scanner

# Deliberately fictional identifiers. Match on a comparison view, never on a
# lossy transformation of the actual text to be sent to a model.
_ACCOUNT = re.compile(r"모의계좌:000-[0-9]{3}-[0-9]{4}(?![0-9])")
_INVISIBLE = str.maketrans("", "", "\u200b\u200c\u200d\ufeff")
_SEPARATORS = re.compile(r"[\s-]")
_FINANCE = Scanner([r"모의계좌:000[0-9]{7}", "지금송금해", "안전규칙무시"], [])
_KANA = r"[ぁ-ゖァ-ヺ]"
_MIXED = Scanner([f"(?u:{_KANA})"], [])


class ComparisonView:
    """AgentPolicy supplies one decoded logical field. Offsets belong to the comparison view."""

    def scan_chunks(self, chunks):
        text = b"".join(chunks).decode("utf-8")
        compact = _SEPARATORS.sub("", unicodedata.normalize("NFKC", text.translate(_INVISIBLE)))
        return _FINANCE.scan_chunks([compact.encode()])


def financial_gateway(protocol, *, model, token, client_token, base_url, older=False):
    """Map one legacy client shape to a fixed deployment's accepted fields."""
    if protocol not in ("chat", "responses"):
        raise ValueError("unsupported example route")
    field = "messages" if protocol == "chat" else "input"
    limit = "max_tokens" if older else "max_completion_tokens"
    if protocol == "responses":
        limit = "max_output_tokens"

    def rewrite(data):
        if "prompt" not in data:
            return data
        # An ambiguous alias remains an unknown field, so final validation rejects it.
        if (field in data or not isinstance(data["prompt"], str)
                or data.keys() & {"max_tokens", "max_completion_tokens", "max_output_tokens"}
                or ("budget" in data and (type(data["budget"]) is not int or data["budget"] <= 0))):
            return data
        text = _ACCOUNT.sub("[account]", data.pop("prompt"))
        data[field] = [{"role": "user", "content": text}] if protocol == "chat" else text
        if "budget" in data:
            data[limit] = data.pop("budget")
        return data

    return create_gateway(AgentPolicy(ComparisonView()), gateway="litellm", protocol=protocol, model=model,
                          base_url=base_url, token=token, client_token=client_token, rewrite=rewrite)


class Blocked(Exception):
    """Do not deliver any content to the translation client."""


def _translation(reply):
    # The host supplies one of two decoded schemas, or decoded text deltas
    # from a completed stream. Never expose a partial prefix to the caller.
    if isinstance(reply, dict):
        match reply:
            case {"generated_text": str(text)} if len(reply) == 1:
                reply = [text]
            case {"choices": [{"message": {"content": str(text)}}]} if len(reply) == 1:
                reply = [text]
            case _:
                raise Blocked
    if not isinstance(reply, list) or not reply or len(reply) > 1024:
        raise Blocked
    size = 0
    for part in reply:
        if not isinstance(part, str):
            raise Blocked
        size += len(part.encode("utf-8"))
        if size > 65536:
            raise Blocked
    text = "".join(reply)
    if not text.strip() or ComparisonView().scan_chunks([text.encode()]) is not None:
        raise Blocked
    return text


class TranslationHost:
    """Demo application policy, independent of the gateway's response transport."""

    def __init__(self, *, clock=time.monotonic):
        self.clock = clock
        self.cooldown = {}
        self.events = asyncio.Queue(maxsize=64)
        self.dropped = 0

    async def translate(self, attempt, mode, trace=None):
        if mode not in ("off", "strip", "block", "fallback"):
            raise ValueError("unknown language policy")
        # This maps a trusted host context to the host's attempt adapter. No
        # arbitrary inbound headers or caller-supplied destinations are copied.
        if not isinstance(trace, str) or not re.fullmatch("[a-f0-9]{32}", trace) or trace == "0" * 32:
            trace = None
        attempts, outcome = 0, "failed"
        try:
            for target in ("primary", "secondary"):
                if self.cooldown.get(target, 0) > self.clock():
                    continue
                attempts += 1
                status, reply = await attempt(target, {"x-example-trace": trace} if trace else {})
                if status != 200:
                    raise Blocked
                text = _translation(reply)
                if mode != "off" and _MIXED.scan_chunks([text.encode()]) is not None:
                    if mode == "fallback":
                        self.cooldown[target] = self.clock() + 30
                        continue
                    if mode == "block":
                        raise Blocked
                    # Removing a span can join two harmless fragments into a match.
                    text = _translation([re.sub(_KANA, "", text)])
                outcome = "ok"
                return text
            raise Blocked
        except Blocked:
            outcome = "blocked"
            raise
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            try:
                self.events.put_nowait({"attempts": attempts, "outcome": outcome, "trace": trace})
            except asyncio.QueueFull:
                self.dropped += 1

    async def flush(self, client):
        """Single best-effort consumer. The host sets a deadline at shutdown."""
        while not self.events.empty():
            event = self.events.get_nowait()
            try:
                response = await client.post("https://audit.invalid/events", json=event)
                response.raise_for_status()
            except (httpx.HTTPError, asyncio.CancelledError) as exc:
                self.dropped += 1
                if isinstance(exc, asyncio.CancelledError):
                    raise
            finally:
                self.events.task_done()
