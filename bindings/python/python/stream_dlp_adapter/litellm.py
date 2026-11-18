"""Pre-call policy enforcement for plain-text LiteLLM Chat Completions."""

from pathlib import Path

import yaml
from litellm.exceptions import GuardrailRaisedException
from litellm.integrations.custom_guardrail import CustomGuardrail
from stream_dlp_native import Scanner

from ._chat_policy import DEFAULT_PATTERNS, DEFAULT_PROXIMITY, SCANNER, UNSUPPORTED_FIELDS, inspect_messages


def _compile_rules(patterns, proximity):
    patterns = DEFAULT_PATTERNS if patterns is None else patterns
    proximity = DEFAULT_PROXIMITY if proximity is None else proximity
    if not patterns and not proximity:
        raise ValueError("at least one DLP rule is required")
    return Scanner(patterns, [tuple(rule) for rule in proximity])


def load_litellm_scanner(path, *, guardrail_name="stream-dlp") -> Scanner:
    """Compile a named, default-on pre-call policy from a single LiteLLM YAML file.

    Each load takes a snapshot. Use literal rules in the selected guardrail and
    reload both the gateway and the proxy when the policy changes.
    """
    try:
        with Path(path).open(encoding="utf-8") as stream:
            config = yaml.safe_load(stream)
    except yaml.YAMLError:
        # YAML diagnostics can include unrelated lines from a provider config.
        raise ValueError("invalid LiteLLM YAML") from None
    if not isinstance(config, dict) or not isinstance(config.get("guardrails"), list):
        raise ValueError("expected a LiteLLM config with a guardrails list")
    if config.get("include"):
        raise ValueError("load_litellm_scanner requires a single, resolved YAML file")
    matches = [entry for entry in config["guardrails"]
               if isinstance(entry, dict) and entry.get("guardrail_name") == guardrail_name]
    if len(matches) != 1:
        raise ValueError(f"expected exactly one guardrail named {guardrail_name!r}")
    params = matches[0].get("litellm_params")
    if not isinstance(params, dict) or params.get("guardrail") != "stream_dlp_adapter.litellm.StreamDlp":
        raise ValueError("expected a stream_dlp_adapter.litellm.StreamDlp guardrail")
    mode = params.get("mode")
    pre_call = mode == "pre_call" or (isinstance(mode, list) and "pre_call" in mode)
    if not pre_call or params.get("default_on") is not True:
        raise ValueError("the selected guardrail must enable pre_call and set default_on to true")
    patterns = params.get("dlp_patterns")
    proximity = params.get("dlp_proximity")
    if any(key.startswith("dlp_") and key not in {"dlp_patterns", "dlp_proximity"}
           for key in params if isinstance(key, str)):
        raise ValueError("unknown StreamDlp rule setting")
    # LiteLLM can resolve settings through a secret manager at startup. An
    # independently started ingress can share the exact policy only from literals.
    if patterns is not None and (
        not isinstance(patterns, list)
        or any(not isinstance(p, str) or p.startswith("os.environ/") for p in patterns)
    ):
        raise ValueError("dlp_patterns must be a list of literal patterns")
    if proximity is not None and (
        not isinstance(proximity, list)
        or any(not isinstance(row, list) or len(row) != 3
               or any(not isinstance(word, str) or word.startswith("os.environ/") for word in row[:2])
               or type(row[2]) is not int for row in proximity)
    ):
        raise ValueError("dlp_proximity must be a list of [literal word, literal word, integer gap]")
    return _compile_rules(patterns, proximity)


class StreamDlp(CustomGuardrail):
    def __init__(self, *, dlp_patterns=None, dlp_proximity=None, **kwargs):
        super().__init__(**kwargs)
        self.scanner = _compile_rules(dlp_patterns, dlp_proximity)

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
