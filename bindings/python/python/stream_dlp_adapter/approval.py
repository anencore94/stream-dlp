"""Bind operator-managed approvals to the exact policy and ordered source bytes."""
import json
import re
import sys
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path

from .agent import _load_json
from .rules import load_agent_policy


def bundle_digest(policy_hash, sources):
    return sha256(bytes.fromhex(policy_hash) + b"".join(bytes.fromhex(s) for s in sources)).hexdigest()


def today():
    return datetime.now(timezone.utc).date()


def load_approved(policy_path, approval_path, protocol):
    digest, sources = sha256(), []
    policy = load_agent_policy(policy_path, digest=digest, sources=sources)
    expected = bundle_digest(digest.hexdigest(), sources)
    try:
        with Path(approval_path).open("rb") as file:
            raw = file.read(16385)
        if len(raw) > 16384:
            raise ValueError
        spec = _load_json(raw.decode("utf-8"))
        if not isinstance(spec, dict) or set(spec) != {
            "owner", "reviewer", "revision", "routes", "expires", "bundle_sha256"
        }:
            raise ValueError
        for key in ("owner", "reviewer", "revision"):
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", spec[key]):
                raise ValueError
        routes = spec["routes"]
        if (spec["owner"].casefold() == spec["reviewer"].casefold()
                or not isinstance(routes, list) or protocol not in routes
                or len(set(routes)) != len(routes) or set(routes) - {"chat", "responses", "anthropic"}
                or spec["bundle_sha256"] != expected):
            raise ValueError
        expires = date.fromisoformat(spec["expires"])
        if expires.isoformat() != spec["expires"] or today() >= expires:
            raise ValueError
    except (ValueError, OSError, TypeError, RecursionError):
        raise ValueError("invalid, mismatched or expired approval") from None
    return policy, spec


def audit_app(app, approval, protocol):
    """Record HTTP decisions without input, output, headers or source paths."""
    from .ingress import _reject

    async def wrapped(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)

        async def audited(event):
            if event["type"] == "http.response.start":
                print(json.dumps(dict(timestamp_utc=datetime.now(timezone.utc).isoformat(),
                                      revision=approval["revision"], bundle_sha256=approval["bundle_sha256"],
                                      protocol=protocol, status=event["status"])), file=sys.stderr, flush=True)
            await send(event)

        if today().isoformat() >= approval["expires"]:
            return await _reject(audited, "Policy approval expired", 503)
        await app(scope, receive, audited)
    return wrapped
