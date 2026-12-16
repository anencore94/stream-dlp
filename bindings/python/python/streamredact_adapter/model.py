"""A dedicated Chat Completions origin with one configured model."""

from .agent import AgentPolicy
from .ingress import ChatDlpIngress, _reject

_PATH = "/v1/chat/completions"
_NUMERIC = {"temperature", "top_p", "presence_penalty", "frequency_penalty"}
_INTEGER = {"max_tokens", "max_completion_tokens", "n", "seed"}
_FIELDS = _NUMERIC | _INTEGER | {
    "model", "messages", "tools", "tool_choice", "stream", "stream_options", "reasoning_effort",
}


class _ModelPolicy(AgentPolicy):
    """Restrict the request envelope before checking the ADK text and function fields."""

    def __init__(self, policy, model, protocol="chat"):
        if not isinstance(policy, AgentPolicy):
            raise TypeError("expected AgentPolicy")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("expected a model alias")
        if policy.cross_turn and protocol != "chat":
            raise ValueError("cross-turn history requires Chat Completions")
        self.protocol = protocol
        super().__init__(policy.scanner, code_index=policy.code_index)
        self.policy = policy
        self.model = model

    def inspect(self, data):
        if data.get("model") != self.model:
            raise ValueError("unexpected model")
        if self.protocol != "chat":
            from .protocols import inspect_request

            return inspect_request(self.policy, self.protocol, data)
        if data.keys() - _FIELDS:
            raise ValueError("unexpected model or request field")
        if any(type(data[k]) not in (int, float) for k in data.keys() & _NUMERIC):
            raise ValueError("expected numeric option")
        if any(type(data[k]) is not int for k in data.keys() & _INTEGER):
            raise ValueError("expected integer option")
        if type(data.get("stream", False)) is not bool:
            raise ValueError("expected stream flag")
        if "stream_options" in data:
            opts = data["stream_options"]
            if (not data.get("stream") or not isinstance(opts, dict)
                    or set(opts) != {"include_usage"} or type(opts["include_usage"]) is not bool):
                raise ValueError("unsupported stream options")
        if data.get("reasoning_effort", "none") not in ("none", "minimal", "low", "medium", "high", "xhigh"):
            raise ValueError("unsupported reasoning effort")
        return self.policy.inspect(data)


class ChatModelGuard:
    """Expose a single model on an otherwise closed ASGI origin.

    The wrapped app authenticates the bearer credential and owns provider routing.
    Only the Authorization and JSON content headers reach it. Responses, including
    SSE, pass through unchanged.
    """

    def __init__(self, app, policy, *, model, max_body_bytes=4 * 1024 * 1024, max_in_flight=8):
        if max_body_bytes is None or max_in_flight is None:
            raise ValueError("the model origin requires bounded admission")
        self.app = app
        self.ingress = ChatDlpIngress(app, _ModelPolicy(policy, model),
                                      max_body_bytes=max_body_bytes, max_in_flight=max_in_flight)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        try:
            headers = _request_headers(scope, _PATH)
        except _Rejected as error:
            return await _reject(send, *error.args)
        await self.ingress({**scope, "headers": headers}, receive, send)


class _Rejected(Exception):
    """A request error with a safe public reason and optional status."""


def _request_headers(scope, path):
    if scope["type"] != "http":
        raise ValueError("unsupported ASGI scope")
    if (scope["path"] != path or scope.get("raw_path", path.encode()) != path.encode()
            or scope.get("query_string")):
        raise _Rejected("Unknown model endpoint", 404)
    if scope["method"] != "POST":
        raise _Rejected("Expected POST", 405)

    headers = []
    seen = set()
    for name, value in scope.get("headers", ()):
        name = name.lower()
        if name not in {b"authorization", b"content-type", b"content-length", b"content-encoding"}:
            continue
        if name in seen:
            raise _Rejected("Duplicate request header")
        seen.add(name)
        if name == b"content-type":
            if value.strip().lower() not in (
                b"application/json", b"application/json;charset=utf-8", b"application/json; charset=utf-8",
            ):
                raise _Rejected("Expected UTF-8 JSON", 415)
            value = b"application/json"
        headers.append((name, value))
    if b"content-type" not in seen:
        raise _Rejected("Expected UTF-8 JSON", 415)
    return headers
