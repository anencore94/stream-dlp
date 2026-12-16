"""Bounded, process-local history for a host that authenticates session and turn IDs."""

import hashlib
import math
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from threading import Lock

from streamredact_native import Scanner, TurnScan


@dataclass
class _Session:
    scan: TurnScan = field(repr=False)
    expires: float
    turn: int = -1
    digest: bytes = field(default=b"", repr=False)
    denied: bool = False
    signals: tuple[int, ...] = ()


def _key(tenant, session):
    if any(not isinstance(s, str) or not s.strip() or len(s) > 256 for s in (tenant, session)):
        raise ValueError("expected bounded nonempty tenant and session IDs")
    return tenant, session


class SignalPolicy:
    """Match selected groups or a count of distinct signals in recent accepted fields.

    A window includes the proposed field. State contains only remaining lifetimes.
    Never commit a denied proposal. The caller owns tenant and session isolation.
    """

    def __init__(self, patterns, *, groups=None, threshold=None, window=None):
        if (not isinstance(patterns, (tuple, list)) or not 1 <= len(patterns) <= 32
                or any(not isinstance(s, str) for s in patterns) or len(set(patterns)) != len(patterns)):
            raise ValueError("expected 1 to 32 distinct signal patterns")
        if window is not None and (type(window) is not int or not 1 <= window <= 4096):
            raise ValueError("expected a signal window of 1 to 4096 accepted fields")
        if (threshold is None) == (groups is None):
            raise ValueError("select either threshold or groups")
        masks = []
        if groups is not None:
            if not isinstance(groups, (tuple, list)) or not 1 <= len(groups) <= 32:
                raise ValueError("expected 1 to 32 signal groups")
            for group in groups:
                if (not isinstance(group, (tuple, list)) or not 1 <= len(group) <= len(patterns)
                        or any(type(i) is not int or not 0 <= i < len(patterns) for i in group)
                        or len(set(group)) != len(group)):
                    raise ValueError("expected distinct signal indices in each group")
                masks.append(sum(1 << i for i in group))
        elif type(threshold) is not int or not 1 <= threshold <= len(patterns):
            raise ValueError("invalid signal threshold")
        self._patterns = tuple(Scanner([p], []) for p in patterns)
        self._masks = tuple(masks)
        self._threshold = threshold
        self._window = window

    def propose(self, previous, data):
        """Return (denied, new state). A denied field returns the original state."""
        remaining = []
        bits = 0
        for i, pattern in enumerate(self._patterns):
            age = previous[i] if previous else 0
            if self._window is not None:
                age = max(0, age - 1)
            if (not age or self._window is not None) and pattern.scan_chunks([data]) is not None:
                age = self._window or 1
            if age:
                bits |= 1 << i
            remaining.append(age)
        deny = (bits.bit_count() >= self._threshold if self._threshold is not None
                else any(bits & mask == mask for mask in self._masks))
        return (True, previous) if deny else (False, tuple(remaining))


class SessionGuard:
    """Inspect ordered byte fields. Only accepted fields contribute to future matches.

    Use authenticated keys and a sequence starting at 0. A denied turn also
    consumes its number. A retry of the latest turn returns its cached decision.
    Treat exceptions as a refusal to dispatch. Call close() at session end.
    """

    def __init__(self, scanner, *, capacity=1024, ttl=300, signals=(), threshold=None, signal_policy=None):
        if not isinstance(scanner, Scanner) or type(capacity) is not int or capacity < 1:
            raise ValueError("expected a scanner and positive capacity")
        if type(ttl) not in (int, float) or not math.isfinite(ttl) or ttl <= 0:
            raise ValueError("expected a positive finite idle lifetime")
        if not isinstance(signals, (tuple, list)):
            raise ValueError("expected signal patterns")
        if signal_policy is not None and not isinstance(signal_policy, SignalPolicy):
            raise ValueError("expected SignalPolicy")
        if signals or threshold is not None:
            if signal_policy is not None:
                raise ValueError("configure signal_policy or signals, not both")
            signal_policy = SignalPolicy(signals, threshold=threshold)
        self._policy = signal_policy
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
            combined, proposed = False, state.signals
            if self._policy is not None:
                combined, proposed = self._policy.propose(state.signals, data)
            state.denied = combined or state.scan.inspect(data)
            if not state.denied:
                state.signals = proposed
            state.turn, state.digest, state.expires = turn, digest, now + self._ttl
            self._states[key] = state
            self._states.move_to_end(key)
            return state.denied

    def close(self, tenant: str, session: str):
        """Release one session without disturbing other tenants."""
        with self._lock:
            self._states.pop(_key(tenant, session), None)
