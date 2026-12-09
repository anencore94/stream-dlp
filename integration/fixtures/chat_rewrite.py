"""Idempotent, synthetic pre-call rewrite used by the wire scenarios."""
from litellm.integrations.custom_guardrail import CustomGuardrail


def rewrite(data):
    for message in data.get("messages", []):
        if message.get("content") == "add test identifier":
            message["content"] = "WHEEL-123456"
        elif message.get("content") == "add demo identifier":
            message["content"] = "DEMO-123456"
        elif message.get("content") == "redact WHEEL-123456":
            message["content"] = "redacted"
    return data


class RewriteGuardrail(CustomGuardrail):
    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        return rewrite(data)
