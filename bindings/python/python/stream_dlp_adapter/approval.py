"""Bind operator-managed approvals to the exact policy and ordered source bytes."""
import json
import os
import stat
import uuid
import asyncio
import re
import sys
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path

from .agent import _audit_context, _load_json
from .rules import load_agent_policy


def bundle_digest(policy_hash, sources):
    return sha256(bytes.fromhex(policy_hash) + b"".join(bytes.fromhex(s) for s in sources)).hexdigest()


def today():
    return datetime.now(timezone.utc).date()


def _verify_signature(path, raw, reviewer, reviewers):
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        raise ValueError("install the signed-approval extra") from None
    with Path(reviewers).open("rb") as stream:
        config = stream.read(65537)
    if len(config) > 65536:
        raise ValueError
    keys = _load_json(config.decode("utf-8"))
    if not isinstance(keys, dict) or reviewer not in keys:
        raise ValueError
    with Path(str(path) + ".sig").open("rb") as stream:
        signature = stream.read(65)
    if len(signature) != 64:
        raise ValueError
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(keys[reviewer])).verify(signature, raw)
    except InvalidSignature:
        raise ValueError from None


def load_approved(policy_path, approval_path, protocol, reviewers=None):
    if reviewers is None:
        raise ValueError("approval requires a trusted reviewer key map")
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
        _verify_signature(approval_path, raw, spec["reviewer"], reviewers)
        expires = date.fromisoformat(spec["expires"])
        if expires.isoformat() != spec["expires"] or today() >= expires:
            raise ValueError
    except (ValueError, OSError, TypeError, RecursionError):
        raise ValueError("invalid, mismatched or expired approval") from None
    return policy, spec


def _append(path, line):
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("expected a regular audit file")
        if line:
            if os.write(fd, line) != len(line):
                raise OSError("incomplete audit record")
            os.fsync(fd)
    finally:
        os.close(fd)


def audit_app(app, approval, protocol, *, audit_file=None, signed=False):
    """Record response starts without input, output, headers or source paths."""
    from .ingress import _reject

    if audit_file is not None:
        _append(audit_file, b"")

    async def wrapped(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        expired = today().isoformat() >= approval["expires"]
        request_id = uuid.uuid4().hex
        started = disconnected = False
        context = {"rule_id": None}

        async def record(event, decision, status=None):
            fields = dict(timestamp_utc=datetime.now(timezone.utc).isoformat(),
                          revision=approval["revision"], bundle_sha256=approval["bundle_sha256"],
                          protocol=protocol, status=status, request_id=request_id,
                          event=event, decision=decision, rule_id=context["rule_id"], signed=signed,
                          reviewer=approval["reviewer"], owner=approval["owner"], expires=approval["expires"])
            line = json.dumps(fields)
            if audit_file is None:
                print(line, file=sys.stderr, flush=True)
            else:
                # Complete any write already started before reporting a disconnect.
                write = asyncio.create_task(asyncio.to_thread(_append, audit_file, (line + "\n").encode()))
                try:
                    await asyncio.shield(write)
                except asyncio.CancelledError:
                    await write
                    raise

        async def observed():
            nonlocal disconnected
            event = await receive()
            if event.get("type") == "http.disconnect":
                disconnected = True
            return event

        async def audited(event):
            nonlocal started, disconnected
            if event["type"] == "http.response.start":
                status = event["status"]
                outcome = ("expired" if expired else "blocked" if context["rule_id"] is not None
                           else "accepted" if 200 <= status < 300 else "rejected")
                await record("response_start", outcome, status)
                try:
                    await send(event)
                except OSError:
                    disconnected = True
                    raise
                started = True
            else:
                await send(event)

        context["record"] = record
        token = _audit_context.set(context)
        try:
            if expired:
                return await _reject(audited, "Policy approval expired", 503)
            await app(scope, observed, audited)
        except asyncio.CancelledError:
            disconnected = True
            raise
        finally:
            _audit_context.reset(token)
            if not started and disconnected:
                await record("disconnect", "aborted")
    return wrapped
