"""Ephemeral dashboard credentials and bounded per-client request budgets."""

import hmac
import re
import secrets
from collections import OrderedDict, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic

from .const import PAIR_LIFETIME, SESSION_LIFETIME

_PAIR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_PAIR_LENGTH = 12
_PAIR_FORMAT = re.compile(r"[A-HJ-NP-Z2-9]{12}", re.ASCII)
_SESSION_FORMAT = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)
_MAX_SESSIONS_PER_DASHBOARD = 32
_MAX_RATE_KEYS = 2048
_RATE_WINDOW = 60
_RATE_LIMITS = {
    "state_ip": 120,
    "state_session": 60,
    "mutation_ip": 120,
    "mutation_session": 60,
    "music_ip": 40,
    "music_session": 25,
    "pair_ip": 8,
    "pair_dashboard": 40,
    "admin_ip": 20,
}


@dataclass(frozen=True, slots=True)
class PairingCode:
    """Digest and deadline for a dashboard's outstanding pairing code."""

    digest: bytes
    deadline: float


@dataclass(frozen=True, slots=True)
class Session:
    """Absolute credential expiry and the origin at pairing."""

    origin: str
    deadline: float


class CredentialStore:
    """Keep only digests, with restart and shutdown invalidating all access."""

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._key = secrets.token_bytes(32)
        self._pairing: dict[str, PairingCode] = {}
        self._sessions: dict[str, dict[bytes, Session]] = {}
        self._budgets: dict[str, OrderedDict[str | bytes, tuple[float, int]]] = (
            defaultdict(OrderedDict)
        )
        self._local_scopes: dict[str, str] = {}
        self.closed = False

    def _digest(self, *parts: str) -> bytes:
        return hmac.digest(self._key, "\0".join(parts).encode(), "sha256")

    def issue_code(self, dashboard: str) -> str:
        """Replace an outstanding code without affecting existing sessions."""
        code = "".join(secrets.choice(_PAIR_ALPHABET) for _ in range(_PAIR_LENGTH))
        self._pairing[dashboard] = PairingCode(
            self._digest("pairing", dashboard, code), self._clock() + PAIR_LIFETIME
        )
        return code

    def exchange(self, dashboard: str, origin: str, code: str) -> str | None:
        """Consume a matching code and return a new session secret, atomically."""
        now = self._clock()
        pending = self._pairing.get(dashboard)
        if pending is None:
            return None
        if pending.deadline <= now:
            del self._pairing[dashboard]
            return None
        code = code.strip().upper() if code.isascii() else ""
        if not _PAIR_FORMAT.fullmatch(code) or not hmac.compare_digest(
            pending.digest, self._digest("pairing", dashboard, code)
        ):
            return None

        sessions = {
            digest: session
            for digest, session in self._sessions.get(dashboard, {}).items()
            if session.deadline > now
        }
        if len(sessions) >= _MAX_SESSIONS_PER_DASHBOARD:
            raise OverflowError
        credential = secrets.token_urlsafe(32)
        sessions[sha256(credential.encode()).digest()] = Session(
            origin, now + SESSION_LIFETIME
        )
        self._sessions[dashboard] = sessions
        del self._pairing[dashboard]
        return credential

    def authenticate(
        self, dashboard: str, origin: str, credential: str | None
    ) -> bytes | None:
        """Return the digest for an unexpired credential in the given scope."""
        if credential is None or not _SESSION_FORMAT.fullmatch(credential):
            return None
        digest = sha256(credential.encode()).digest()
        return digest if self.session_valid(dashboard, origin, digest) else None

    def session_valid(self, dashboard: str, origin: str, digest: bytes) -> bool:
        """Recheck a deferred operation without retaining the browser cookie."""
        sessions = self._sessions.get(dashboard)
        if sessions is None or (session := sessions.get(digest)) is None:
            return False
        return session.deadline > self._clock() and session.origin == origin

    def revoke_session(self, dashboard: str, digest: bytes) -> None:
        """Invalidate the current session."""
        self._sessions[dashboard].pop(digest, None)

    def revoke_dashboard(self, dashboard: str) -> None:
        """Invalidate every credential scoped to this dashboard."""
        self._sessions.pop(dashboard, None)
        self._pairing.pop(dashboard, None)

    def change_dashboard(self, dashboard: str, *, local: bool) -> None:
        """Invalidate stale browser proofs when the targets behind aliases change."""
        self.revoke_dashboard(dashboard)
        if local:
            self._local_scopes[dashboard] = secrets.token_hex(16)
        else:
            self._local_scopes.pop(dashboard, None)

    def close(self) -> None:
        """Invalidate all credentials and release runtime state at shutdown."""
        self.closed = True
        self._sessions.clear()
        self._pairing.clear()
        self._budgets.clear()
        self._local_scopes.clear()

    def csrf_token(self, purpose: str, dashboard: str, origin: str, key: str) -> str:
        """Derive a purpose-bound CSRF proof without storing a browser secret."""
        scope = self._local_scopes.get(dashboard, "") if purpose == "local" else ""
        return self._digest("csrf", purpose, dashboard, origin, key, scope).hex()

    def allow(self, category: str, key: str | bytes) -> bool:
        """Apply a fixed-window budget without growing indefinitely."""
        now = self._clock()
        entries = self._budgets[category]
        while entries and next(iter(entries.values()))[0] <= now:
            entries.popitem(last=False)
        if key not in entries and len(entries) >= _MAX_RATE_KEYS:
            return False
        deadline, count = entries.get(key, (now + _RATE_WINDOW, 0))
        if count >= _RATE_LIMITS[category]:
            return False
        entries[key] = (deadline, count + 1)
        return True
