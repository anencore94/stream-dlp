"""Offline validation of a single unified StreamRedact guardrail."""
from .findings import unified_rules


def validate_config(path):
    import yaml

    class UniqueLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            result = super().construct_mapping(node, deep)
            if len(result) != len(node.value):
                raise ValueError("duplicate key")
            return result

    with open(path, "rb") as stream:
        data = stream.read(1048577)
    if len(data) > 1048576:
        raise ValueError("configuration too large")
    try:
        loader = UniqueLoader(data)
        try:
            config = loader.get_single_data()
        finally:
            loader.dispose()
    except yaml.YAMLError:
        raise ValueError("invalid YAML") from None
    entries = config.get("guardrails") if isinstance(config, dict) else None
    if not isinstance(entries, list) or "include" in config or any(not isinstance(e, dict) for e in entries):
        raise ValueError("expected standalone guardrails")
    entry, = [e for e in entries if e.get("guardrail_name") == "streamredact"]
    params = entry.get("litellm_params")
    if not isinstance(params, dict):
        raise ValueError("missing parameters")
    params = dict(params)
    if (params.pop("guardrail", None) != "streamredact_adapter.litellm.StreamRedactGuardrail"
            or params.pop("default_on", None) is not True
            or params.pop("mode", None) not in (["pre_call", "post_call"], ["post_call", "pre_call"])):
        raise ValueError("expected unified request and reply hooks")
    return unified_rules(params)[1]
