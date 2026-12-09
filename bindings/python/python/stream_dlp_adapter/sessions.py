"""Bounded, process-local history for a host that authenticates session and turn IDs."""

import hashlib
import math
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from threading import Lock

from stream_dlp_native import Scanner, TurnScan


@dataclass
class _Session:
    scan: TurnScan = field(repr=False)
    expires: float
    turn: int = -1
    digest: bytes = field(default=b"", repr=False)
    denied: bool = False
    signals: int = 0


def _key(tenant, session):
    if any(not isinstance(s, str) or not s.strip() or len(s) > 256 for s in (tenant, session)):
        raise ValueError("expected bounded nonempty tenant and session IDs")
    return tenant, session


class SessionGuard:
    """Inspect ordered byte fields. Only accepted fields contribute to future matches.

    Use authenticated keys and a sequence starting at 0. A denied turn also
    consumes its number. A retry of the latest turn returns its cached decision.
    Treat exceptions as a refusal to dispatch. Call close() at session end.
    """

    def __init__(self, scanner, *, capacity=1024, ttl=300, signals=(), threshold=None):
        if not isinstance(scanner, Scanner) or type(capacity) is not int or capacity < 1:
            raise ValueError("expected a scanner and positive capacity")
        if type(ttl) not in (int, float) or not math.isfinite(ttl) or ttl <= 0:
            raise ValueError("expected a positive finite idle lifetime")
        if (not isinstance(signals, (tuple, list)) or len(signals) > 32
                or any(not isinstance(s, str) for s in signals) or len(set(signals)) != len(signals)
                or (signals and (type(threshold) is not int or not 1 <= threshold <= len(signals)))
                or (not signals and threshold is not None)):
            raise ValueError("expected distinct signal patterns and a valid threshold")
        self._signals = [Scanner([pattern], []) for pattern in signals]
        self._threshold = threshold
        self._scanner = scanner
        self._capacity = capacity
        self._ttl = ttl
        self._states = OrderedDict()
        self._lock = Lock()

    def inspect(self, tenant: str, session: str, turn: int, data: bytes) -> bool:
        key = _key(tenant, session)
        if type(turn) is not int or not 0 <= turn < 2**63 or not isinstance(data, bytes):
            raise ValueError("expected an ordered turn number and bytes")
        digest = hashlib.sha256(data).digest()
        with self._lock:
            now = time.monotonic()
            while self._states and next(iter(self._states.values())).expires <= now:
                self._states.popitem(last=False)
            state = self._states.get(key)
            if state is None:
                if turn != 0:
                    raise ValueError("missing or expired session")
                if len(self._states) >= self._capacity:
                    raise BufferError("session capacity reached")
                state = _Session(self._scanner.turn_scan(), now + self._ttl)
            if turn == state.turn and digest == state.digest:
                return state.denied
            if turn != state.turn + 1:
                raise ValueError("conflicting or out-of-order turn")
            bits = state.signals
            for index, signal in enumerate(self._signals):
                if not bits & (1 << index) and signal.scan_chunks([data]) is not None:
                    bits |= 1 << index
            combined = self._threshold is not None and bits.bit_count() >= self._threshold
            state.denied = combined or state.scan.inspect(data)
            if not state.denied:
                state.signals = bits
            state.turn, state.digest, state.expires = turn, digest, now + self._ttl
            self._states[key] = state
            self._states.move_to_end(key)
            return state.denied

    def close(self, tenant: str, session: str):
        """Release one session without disturbing other tenants."""
        with self._lock:
            self._states.pop(_key(tenant, session), None)
