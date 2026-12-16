"""Closed text and client function subsets of Responses and Anthropic Messages."""

import math

from .agent import AgentPolicy, _call_fields, _identifier, _json_fields, _result_fields

_COMMON = {"model", "stream", "temperature", "top_p", "tools", "tool_choice"}
_RESPONSES = _COMMON | {"input", "instructions", "max_output_tokens", "parallel_tool_calls", "store"}
_ANTHROPIC = _COMMON | {"messages", "system", "max_tokens"}


def _shape(obj, keys):
    if not isinstance(obj, dict) or obj.keys() - keys:
        raise ValueError("unsupported request object or field")


def _items(value):
    if not isinstance(value, list) or not value:
        raise ValueError("expected a non-empty list")
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("expected a request object")
        yield item


def _text(value):
    if not isinstance(value, str):
        raise ValueError("expected text")
    return value


def _text_block(block, kind):
    _shape(block, {"type", "text"})
    if block.get("type") != kind:
        raise ValueError("unsupported content block")
    return _text(block.get("text"))


def _content(content, kind, *, result=False):
    if isinstance(content, str):
        if result:
            yield from _result_fields(content)
        else:
            yield content
        return
    parts = [_text_block(block, kind) for block in _items(content)]
    if result:
        for part in parts:
            yield from _result_fields(part)
        if len(parts) > 1:
            yield from _result_fields("".join(parts))
    else:
        yield from parts


def _responses(data):
    if "instructions" in data:
        yield _text(data["instructions"])
    value = data.get("input")
    if isinstance(value, str):
        yield value
        return
    for item in _items(value):
        kind = item.get("type", "message")
        if kind == "message":
            _shape(item, {"type", "role", "content"})
            if item.get("role") not in ("user", "assistant", "developer", "system"):
                raise ValueError("unsupported message role")
            yield from _content(item.get("content"), "input_text")
        elif kind in ("function_call", "function_call_output"):
            keys = {"type", "call_id", "id", "status"}
            _shape(item, keys | ({"name", "arguments"} if kind == "function_call" else {"output"}))
            if item.get("status", "completed") != "completed":
                raise ValueError("expected a completed tool interaction")
            if "id" in item:
                yield _identifier(item["id"])
            yield _identifier(item.get("call_id"))
            if kind == "function_call":
                yield from _call_fields(item.get("name"), item.get("arguments"))
            else:
                yield from _content(item.get("output"), "input_text", result=True)
        else:
            raise ValueError("unsupported Responses input item")


def _anthropic(data):
    if "system" in data:
        yield from _content(data["system"], "text")
    for message in _items(data.get("messages")):
        _shape(message, {"role", "content"})
        role = message.get("role")
        if role not in ("user", "assistant"):
            raise ValueError("unsupported message role")
        content = message.get("content")
        if isinstance(content, str):
            yield content
            continue
        for block in _items(content):
            if role == "assistant" and block.get("type") == "tool_use":
                _shape(block, {"type", "id", "name", "input"})
                yield _identifier(block.get("id"))
                yield _identifier(block.get("name"))
                if not isinstance(block.get("input"), dict):
                    raise ValueError("expected a tool input object")
                yield from _json_fields(block["input"])
            elif role == "user" and block.get("type") == "tool_result":
                _shape(block, {"type", "tool_use_id", "content", "is_error"})
                if type(block.get("is_error", False)) is not bool:
                    raise ValueError("expected a boolean tool error flag")
                yield _identifier(block.get("tool_use_id"))
                yield from _content(block.get("content"), "text", result=True)
            else:
                yield _text_block(block, "text")


def _tools(data, responses):
    schema = "parameters" if responses else "input_schema"
    tools = data.get("tools", [])
    if not isinstance(tools, list):
        raise ValueError("expected a list of tools")
    for tool in tools:
        _shape(tool, {"type", "name", "description", "strict", schema})
        if (responses and tool.get("type") != "function") or (
            not responses and tool.get("type", "custom") != "custom"
        ):
            raise ValueError("unsupported tool definition")
        _identifier(tool.get("name"))
        if "description" in tool:
            _text(tool["description"])
        if type(tool.get("strict", False)) is not bool or not isinstance(tool.get(schema), dict):
            raise ValueError("expected a tool schema and optional boolean strict flag")
        if not responses and tool[schema].get("type") != "object":
            raise ValueError("expected an object input schema")
        yield from _json_fields(tool)
    if "tool_choice" in data:
        choice = data["tool_choice"]
        if responses and choice in ("none", "auto", "required"):
            yield choice
            return
        _shape(choice, {"type", "name"})
        if choice.get("type") == ("function" if responses else "tool"):
            _identifier(choice.get("name"))
        elif responses or choice.get("type") not in ("auto", "any", "none") or "name" in choice:
            raise ValueError("unsupported tool choice")
        yield from _json_fields(choice)


def inspect_request(policy: AgentPolicy, protocol: str, data: dict) -> bool:
    """Return True to block, False to allow, or raise ValueError for unsupported input."""
    if policy.cross_turn:
        raise ValueError("cross-turn history requires Chat Completions")
    if protocol not in ("responses", "anthropic"):
        raise ValueError("unsupported request protocol")
    responses = protocol == "responses"
    _shape(data, _RESPONSES if responses else _ANTHROPIC)
    _identifier(data.get("model"))
    for key in ("stream", "parallel_tool_calls"):
        if type(data.get(key, False)) is not bool:
            raise ValueError("expected a boolean request option")
    if data.get("store", False) is not False:
        raise ValueError("unsupported storage option")
    for key in ("temperature", "top_p"):
        value = data.get(key, 0)
        if type(value) is not int and (type(value) is not float or not math.isfinite(value)):
            raise ValueError("expected a finite numeric option")
    limit = data.get("max_output_tokens", 1) if responses else data.get("max_tokens")
    if type(limit) is not int or limit < 1:
        raise ValueError("expected a positive token limit")
    if policy._matches(_tools(data, responses)) or policy._matches(
            _responses(data) if responses else _anthropic(data)):
        return True
    if not policy.join_tool_results:
        return False
    if responses:
        items = data["input"]
        return isinstance(items, list) and policy._adjacent_results(
            item["output"] if item.get("type") == "function_call_output" else None for item in items)
    return any(policy._adjacent_results(
        item["content"] if item.get("type") == "tool_result" else None for item in message["content"])
        for message in data["messages"] if isinstance(message["content"], list))
