"""Pre-call policy enforcement for plain-text LiteLLM Chat Completions."""

from litellm.exceptions import GuardrailRaisedException
from litellm.integrations.custom_guardrail import CustomGuardrail
from stream_dlp_native import Scanner

from ._chat_policy import DEFAULT_PATTERNS, DEFAULT_PROXIMITY, SCANNER, UNSUPPORTED_FIELDS, inspect_messages


class StreamDlp(CustomGuardrail):
    def __init__(self, *, dlp_patterns=None, dlp_proximity=None, **kwargs):
        super().__init__(**kwargs)
        patterns = DEFAULT_PATTERNS if dlp_patterns is None else dlp_patterns
        proximity = DEFAULT_PROXIMITY if dlp_proximity is None else dlp_proximity
        if not patterns and not proximity:
            raise ValueError("at least one DLP rule is required")
        self.scanner = Scanner(patterns, [tuple(rule) for rule in proximity])

    def inspect(self, data):
        return inspect_messages(data, self.scanner)

    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        try:
            if call_type != "acompletion":
                raise ValueError("only Chat Completions is supported")
            blocked = self.inspect(data)
        except (ValueError, UnicodeError) as exc:
            raise GuardrailRaisedException(
                guardrail_name=self.guardrail_name, message="Unsupported DLP input"
            ) from exc
        if blocked:
            raise GuardrailRaisedException(
                guardrail_name=self.guardrail_name, message="Request matched DLP policy", blocked_content=True
            )
        return data
