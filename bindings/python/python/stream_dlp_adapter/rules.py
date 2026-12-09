"""Compile an operator-owned policy locally, without importing a gateway SDK."""

from pathlib import Path

from stream_dlp_native import CodeIndex, Scanner

from ._chat_policy import DEFAULT_PATTERNS, DEFAULT_PROXIMITY
from .agent import AgentPolicy, _load_json


def load_agent_policy(path) -> AgentPolicy:
    """Read a strict JSON policy. Omitted rule families are disabled."""
    try:
        with Path(path).open("rb") as file:
            raw = file.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError
        data = _load_json(raw.decode("utf-8"))
    except (OSError, ValueError):
        raise ValueError("expected a readable UTF-8 JSON policy up to 1 MiB") from None
    fields = {"dlp_patterns", "dlp_proximity", "dlp_code_files", "dlp_code_width", "dlp_normalize", "dlp_cross_turn"}
    if not isinstance(data, dict) or data.keys() - fields:
        raise ValueError("unexpected agent policy field")
    patterns = data.setdefault("dlp_patterns", [])
    pairs = data.setdefault("dlp_proximity", [])
    if not isinstance(patterns, list) or any(not isinstance(p, str) for p in patterns):
        raise ValueError("dlp_patterns must be a list of strings")
    if not isinstance(pairs, list) or any(
        not isinstance(row, list) or len(row) != 3 or not all(isinstance(x, str) for x in row[:2])
        or type(row[2]) is not int or not 0 <= row[2] <= 1024 for row in pairs
    ):
        raise ValueError("expected keyword pairs with non-negative byte gaps")
    try:
        return _compile_rules({**data, "dlp_agent_mode": True})
    except (ValueError, OverflowError, TypeError):
        raise ValueError("invalid DLP rule or reference file") from None


def _load_code_index(files, width):
    if not isinstance(files, list) or not files:
        raise ValueError("dlp_code_files must be a non-empty list of absolute paths")
    if type(width) is not int or not 32 <= width <= 1024:
        raise ValueError("dlp_code_width must be an integer from 32 to 1024")
    remaining = 1024 * 1024
    sources = []
    for name in files:
        if not isinstance(name, str) or not Path(name).is_absolute():
            raise ValueError("expected an absolute reference file path")
        try:
            path = Path(name)
            if not path.is_file():
                raise ValueError("expected a regular reference file")
            with path.open("rb") as file:
                source = file.read(remaining + 1)
        except OSError:
            raise ValueError("could not read a reference file") from None
        remaining -= len(source)
        if remaining < 0:
            raise ValueError("code references exceed 1 MiB")
        sources.append(source)
    return CodeIndex(sources, width=width)


def _compile_rules(params):
    if "dlp_policy_file" in params:
        if any(k.startswith("dlp_") and k != "dlp_policy_file" for k in params if isinstance(k, str)):
            raise ValueError("use dlp_policy_file alone or use inline rules")
        path = params["dlp_policy_file"]
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise ValueError("dlp_policy_file must be an absolute path")
        return load_agent_policy(path)

    allowed = {"dlp_patterns", "dlp_proximity", "dlp_agent_mode", "dlp_code_files", "dlp_code_width", "dlp_normalize", "dlp_cross_turn"}
    if any(key.startswith("dlp_") and key not in allowed for key in params if isinstance(key, str)):
        raise ValueError("unknown StreamDlp rule setting")
    agent = params.get("dlp_agent_mode", False)
    if not isinstance(agent, bool):
        raise ValueError("dlp_agent_mode must be a boolean")
    normalize = params.get("dlp_normalize", False)
    if type(normalize) is not bool or (normalize and not agent):
        raise ValueError("dlp_normalize requires agent mode and a boolean")
    cross_turn = params.get("dlp_cross_turn", False)
    if type(cross_turn) is not bool or (cross_turn and not agent):
        raise ValueError("dlp_cross_turn requires agent mode and a boolean")
    code_index = None
    if "dlp_code_files" in params or "dlp_code_width" in params:
        if not agent:
            raise ValueError("code references require dlp_agent_mode")
        code_index = _load_code_index(params.get("dlp_code_files"), params.get("dlp_code_width", 64))
    patterns = params.get("dlp_patterns")
    proximity = params.get("dlp_proximity")
    patterns = DEFAULT_PATTERNS if patterns is None else patterns
    proximity = DEFAULT_PROXIMITY if proximity is None else proximity
    if not patterns and not proximity and code_index is None:
        raise ValueError("at least one DLP rule is required")
    scanner = Scanner(patterns, [tuple(rule) for rule in proximity])
    if not agent:
        return scanner
    return AgentPolicy(scanner, code_index=code_index, normalize=normalize, cross_turn=cross_turn)
