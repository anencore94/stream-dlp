"""Shared policy for decoded plain-text Chat Completions messages."""

from streamredact_native import Scanner

DEFAULT_PATTERNS = (r"\bDEMO-[0-9]{6}\b",)
DEFAULT_PROXIMITY = (("account", "transfer", 12),)
SCANNER = Scanner(DEFAULT_PATTERNS, DEFAULT_PROXIMITY)
UNSUPPORTED_FIELDS = (
    "tools", "functions", "function_call", "tool_choice", "prompt", "input",
    "response_format", "prediction", "extra_body", "extra_headers",
)


def inspect_messages(data, scanner=SCANNER):
    if any(data.get(field) for field in UNSUPPORTED_FIELDS):
        raise ValueError("unsupported request field")
    messages = data.get("messages")
    if not isinstance(messages, list):
        raise ValueError("expected chat messages")
    for message in messages:
        if not isinstance(message, dict) or set(message) - {"role", "content"}:
            raise ValueError("unsupported message shape")
        content = message.get("content")
        if not isinstance(content, str):
            raise ValueError("only text messages are supported")
        if scanner.scan_chunks([content.encode("utf-8")]) is not None:
            return True
    return False
