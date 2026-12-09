"""Guard a dedicated, stateless MCP Streamable HTTP server in JSON response mode."""

import json
from threading import BoundedSemaphore

from .agent import AgentPolicy, _json_strings, _load_json
from .ingress import _declared_over_limit, _reject

_NOTIFICATION = "notifications/initialized"
_METHODS = {"server/discover", "initialize", _NOTIFICATION, "ping", "tools/list", "tools/call"}


def _json_headers(headers, *, optional=False):
    types = []
    for name, value in headers:
        name = name.lower()
        if name == b"content-type":
            types.append(value.strip().lower())
        if name == b"mcp-session-id" or (name == b"content-encoding" and value.strip().lower() != b"identity"):
            return False
    if not types:
        return optional
    return len(types) == 1 and types[0] in (
        b"application/json", b"application/json;charset=utf-8", b"application/json; charset=utf-8",
    )


def _request(body):
    message = _load_json(body.decode("utf-8"))
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or set(message) - {
        "jsonrpc", "id", "method", "params"
    }:
        raise ValueError
    method, params = message.get("method"), message.get("params", {})
    if not isinstance(method, str) or method not in _METHODS or not isinstance(params, dict):
        raise ValueError
    if method == _NOTIFICATION:
        if "id" in message:
            raise ValueError
    elif type(message.get("id")) not in (str, int):
        raise ValueError
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or not name.strip() or not isinstance(params.get("arguments", {}), dict):
            raise ValueError
    return message


def _response(request, body):
    message = _load_json(body.decode("utf-8"))
    if (not isinstance(message, dict) or set(message) != {"jsonrpc", "id", "result"}
            or message["jsonrpc"] != "2.0" or type(message["id"]) not in (str, int)
            or message["id"] != request["id"] or not isinstance(message["result"], dict)):
        raise ValueError
    result = message["result"]
    if request["method"] == "tools/call":
        if not isinstance(result.get("content"), list) or not isinstance(result.get("structuredContent", {}), dict):
            raise ValueError
        for item in result["content"]:
            if not isinstance(item, dict) or item.get("type") != "text" or not isinstance(item.get("text"), str):
                raise ValueError
    return message


def _blocked(policy, message):
    # The envelope is already decoded. Check keys, metadata and IDs too, and
    # decode an embedded JSON document in a text result or argument once more.
    if any(policy.inspect_tool_result(text) for text in _json_strings(message)):
        return True
    if message.get("method") == "tools/call":
        params = message["params"]
        arguments = json.dumps(params.get("arguments", {}), ensure_ascii=False, separators=(",", ":"))
        return policy.inspect_tool_call(params["name"], arguments)
    return False


async def _reply(send, status, body):
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
    ]})
    await send({"type": "http.response.body", "body": body})


async def _deny(send, policy, request):
    # Transport errors can tear down a client's MCP session. A tool failure
    # preserves it. Never echo an identifier that itself tripped a rule.
    if request["method"] != "tools/call" or policy.inspect_tool_result(str(request["id"])):
        return await _reject(send, "MCP blocked", 403)
    body = json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {
        "isError": True, "content": [{"type": "text", "text": "Blocked by DLP policy"}],
    }}, ensure_ascii=False).encode()
    await _reply(send, 200, body)


class McpGuard:
    """Check POST /mcp before dispatch and hold JSON results before releasing them.

    Wrap an operator-controlled ASGI app. A rejected result cannot undo a tool
    invocation. The byte limit applies separately to the request and response.
    """

    def __init__(self, app, policy, *, max_body_bytes=4 * 1024 * 1024, max_in_flight=8):
        if not isinstance(policy, AgentPolicy):
            raise TypeError("McpGuard requires AgentPolicy")
        for limit in (max_body_bytes, max_in_flight):
            if type(limit) is not int or limit <= 0:
                raise ValueError("MCP limits must be positive integers")
        self.app = app
        self.policy = policy
        self.max_body_bytes = max_body_bytes
        self._slots = BoundedSemaphore(max_in_flight)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] != "http":
            raise ValueError("unsupported ASGI scope")
        if scope["path"] != "/mcp" or scope.get("raw_path", b"/mcp") != b"/mcp" or scope.get("query_string"):
            return await _reject(send, "Unknown MCP endpoint", 404)
        if scope["method"] != "POST":
            await send({"type": "http.response.start", "status": 405,
                        "headers": [(b"allow", b"POST"), (b"content-length", b"0")]})
            return await send({"type": "http.response.body", "body": b""})
        headers = scope.get("headers", ())
        if not _json_headers(headers):
            return await _reject(send, "Expected stateless MCP JSON", 415)
        if _declared_over_limit(headers, self.max_body_bytes):
            return await _reject(send, "MCP request too large", 413)
        if not self._slots.acquire(blocking=False):
            return await _reject(send, "MCP capacity reached", 429)
        try:
            await self._exchange(scope, receive, send)
        finally:
            self._slots.release()

    async def _exchange(self, scope, receive, send):
        body = bytearray()
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return
            if event["type"] != "http.request":
                return await _reject(send, "Invalid MCP body")
            chunk = event.get("body", b"")
            if len(body) + len(chunk) > self.max_body_bytes:
                return await _reject(send, "MCP request too large", 413)
            body.extend(chunk)
            if not event.get("more_body"):
                break
        try:
            request = _request(body)
            if _blocked(self.policy, request):
                return await _deny(send, self.policy, request)
        except ValueError:
            return await _reject(send, "Invalid MCP body")

        async def replay():
            nonlocal body
            if body is None:
                return await receive()
            data, body = bytes(body), None
            return {"type": "http.request", "body": data}

        reply = bytearray()
        started = done = False
        status = 202 if request["method"] == _NOTIFICATION else 200

        async def capture(event):
            nonlocal started, done
            if not started:
                if (event["type"] != "http.response.start" or event["status"] != status
                        or not _json_headers(event.get("headers", ()), optional=status == 202)):
                    raise ValueError
                started = True
                return
            chunk = event.get("body", b"")
            if done or event["type"] != "http.response.body" or len(reply) + len(chunk) > self.max_body_bytes:
                raise ValueError
            reply.extend(chunk)
            done = not event.get("more_body")

        try:
            await self.app(scope, replay, capture)
            if not done or (status == 202 and reply):
                raise ValueError
            blocked = status == 200 and _blocked(self.policy, _response(request, reply))
        except Exception:  # noqa: BLE001
            # An app or transport error can include the unfiltered tool output.
            return await _reject(send, "Invalid MCP response", 502)
        if blocked:
            return await _deny(send, self.policy, request)
        await _reply(send, status, bytes(reply))
