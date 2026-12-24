"""Process-local launch tickets, short-lived bearer sessions, and identity records.

`ViewerSessions` issues HMAC-signed one-time Work Object launch tickets and
exchanges them for bearer tokens stored only by SHA-256 digest. Also exports
`ViewerSessionIdentity`, `DatabaseSessionIdentity`, `launch_reference`,
lifetime and cache defaults, and session or launch error types.
"""

import hashlib
import hmac
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from time import monotonic, time

from cachetools import TTLCache

from rowside.auth.models import ViewerSessionCredentials
from rowside.domain.viewer_launch import ViewerLaunchContext
from rowside.domain.viewer_scope import DatabaseViewerScope, ViewerScope

DEFAULT_LAUNCH_TTL_SECONDS = 120
DEFAULT_SESSION_TTL_SECONDS = 600
MAX_CREDENTIAL_TTL_SECONDS = 600
DEFAULT_MAX_LAUNCHES = 1024
DEFAULT_MAX_SESSIONS = 1024


class InvalidLaunchTicketError(ValueError):
    """Report an expired, altered, or already exchanged launch ticket."""


class InvalidViewerSessionError(ValueError):
    """Report an unknown, expired, or revoked viewer session."""


class ViewerCapacityError(RuntimeError):
    """Report that accepting another credential would evict a live one."""


@dataclass(frozen=True)
class ViewerSessionIdentity:
    """Identify a live viewer launch and its worker scope."""

    session_id: str
    scope: ViewerScope
    launch: ViewerLaunchContext = ViewerLaunchContext()


@dataclass(frozen=True)
class DatabaseSessionIdentity:
    """Identify a live database-reader launch without a Slack file ID."""

    session_id: str
    scope: DatabaseViewerScope
    launch: ViewerLaunchContext = ViewerLaunchContext()


@dataclass(frozen=True)
class _PendingLaunch:
    scope: ViewerScope | DatabaseViewerScope
    expires_at: int
    launch: ViewerLaunchContext = ViewerLaunchContext()


@dataclass(frozen=True)
class _ActiveSession:
    scope: ViewerScope | DatabaseViewerScope
    expires_at: int
    launch_reference: str
    launch: ViewerLaunchContext = ViewerLaunchContext()


class ViewerSessions:
    """In-memory launch ticket and bearer session store backed by bounded `TTLCache`s.

    All operations synchronize behind a threading lock and store active
    sessions keyed by the bearer token's SHA-256 digest rather than raw tokens.
    Callers must verify Slack file or database access before calling
    `issue_launch`. Multi-replica deployments require shared session state.
    """

    def __init__(
        self,
        signing_key: bytes,
        *,
        launch_ttl_seconds: int = DEFAULT_LAUNCH_TTL_SECONDS,
        session_ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS,
        max_launches: int = DEFAULT_MAX_LAUNCHES,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        wall_clock: Callable[[], float] = time,
        cache_clock: Callable[[], float] = monotonic,
    ) -> None:
        """Configure credential lifetimes and cache limits.

        Args:
            signing_key: Secret of at least 32 random bytes, kept on the API host.
            launch_ttl_seconds: Lifetime of a one-time Work Object URL ticket.
            session_ttl_seconds: Lifetime of the exchanged bearer credential.
            max_launches: Maximum pending tickets held by this API process.
            max_sessions: Maximum active bearer sessions held by this API process.
            wall_clock: Time source used for signed expiration timestamps.
            cache_clock: Monotonic time source used by the bounded caches.

        Raises:
            ValueError: If the key, lifetime, or cache bound is invalid.
        """
        if len(signing_key) < 32:
            raise ValueError("Viewer signing key must contain at least 32 bytes")
        if not 1 <= launch_ttl_seconds <= MAX_CREDENTIAL_TTL_SECONDS:
            raise ValueError("Launch lifetime must be between 1 and 600 seconds")
        if not 1 <= session_ttl_seconds <= MAX_CREDENTIAL_TTL_SECONDS:
            raise ValueError("Session lifetime must be between 1 and 600 seconds")
        if max_launches < 1 or max_sessions < 1:
            raise ValueError("Viewer cache bounds must be positive")
        self._key = signing_key
        self._launch_ttl = launch_ttl_seconds
        self._session_ttl = session_ttl_seconds
        self._wall_clock = wall_clock
        self._lock = Lock()
        self._pending: TTLCache[str, _PendingLaunch] = TTLCache(
            maxsize=max_launches, ttl=launch_ttl_seconds, timer=cache_clock
        )
        self._sessions: TTLCache[str, _ActiveSession] = TTLCache(
            maxsize=max_sessions, ttl=session_ttl_seconds, timer=cache_clock
        )

    def issue_launch(self, scope: ViewerScope | DatabaseViewerScope, launch: ViewerLaunchContext | None = None) -> str:
        """Issue an HMAC-SHA256 signed one-time ticket after the caller checks access.

        Prunes expired tickets first, then encodes `v1.<nonce>.<expires_at>.<sig>`
        and records the pending launch until `exchange` consumes it or it
        expires.

        Args:
            scope: Slack user and file or database source whose access was checked.
            launch: Verified message destination and optional shared-view target.

        Returns:
            Signed opaque ticket for the Work Object preview URL.

        Raises:
            ViewerCapacityError: If the pending-ticket cache is still full
                after pruning expired entries.
        """
        with self._lock:
            now = self._wall_clock()
            _prune_expired(self._pending, now)
            if len(self._pending) >= self._pending.maxsize:
                raise ViewerCapacityError("Too many pending viewer launches")
            nonce = secrets.token_urlsafe(24)
            while nonce in self._pending:
                nonce = secrets.token_urlsafe(24)
            expires_at = int(now) + self._launch_ttl
            signed_part = f"v1.{nonce}.{expires_at}"
            signature = hmac.new(self._key, signed_part.encode("ascii"), hashlib.sha256).hexdigest()
            self._pending[nonce] = _PendingLaunch(
                scope=scope, expires_at=expires_at, launch=launch or ViewerLaunchContext()
            )
            return f"{signed_part}.{signature}"

    def exchange(self, ticket: str) -> ViewerSessionCredentials:
        """Consume a valid launch ticket once and create a short-lived session.

        The launch stays pending until the session and its response are ready.

        Raises:
            InvalidLaunchTicketError: If the ticket is malformed, altered, expired, or already used.
            ViewerCapacityError: If issuing a session would evict a live credential.
        """
        nonce, expiration = self._validated_ticket(ticket)
        with self._lock:
            now = self._wall_clock()
            pending = self._pending_launch(nonce, expiration, now)
            _prune_expired(self._sessions, now)
            if len(self._sessions) >= self._sessions.maxsize:
                raise ViewerCapacityError("Too many active viewer sessions")
            session_token = secrets.token_urlsafe(32)
            while _token_digest(session_token) in self._sessions:
                session_token = secrets.token_urlsafe(32)
            expires_at = int(now) + self._session_ttl
            reference = launch_reference(ticket)
            credentials = ViewerSessionCredentials(
                token=session_token, expires_at=expires_at, launch_reference=reference
            )
            self._sessions[_token_digest(session_token)] = _ActiveSession(
                scope=pending.scope, expires_at=expires_at, launch_reference=reference, launch=pending.launch
            )
            self._pending.pop(nonce, None)
            return credentials

    def inspect_launch(self, ticket: str) -> ViewerScope | DatabaseViewerScope:
        """Validate a pending iframe URL without consuming its ticket.

        Raises:
            InvalidLaunchTicketError: If the ticket is altered, expired, or already used.
        """
        nonce, expiration = self._validated_ticket(ticket)
        with self._lock:
            return self._pending_launch(nonce, expiration, self._wall_clock()).scope

    def authenticate(self, session_token: str) -> ViewerScope:
        """Return the `ViewerScope` of a live file-viewer bearer session.

        Raises:
            InvalidViewerSessionError: If the token is absent, expired,
                revoked, or belongs to a database session.
        """
        identity = self.authenticate_identity(session_token)
        if not isinstance(identity, ViewerSessionIdentity):
            raise InvalidViewerSessionError("Viewer session belongs to another source type")
        return identity.scope

    def authenticate_identity(self, session_token: str) -> ViewerSessionIdentity | DatabaseSessionIdentity:
        """Authenticate `session_token` and return its file or database session identity.

        `session_id` is the token's 64-hex SHA-256 digest. Raises
        `InvalidViewerSessionError` if the token is empty, over 128 chars,
        unknown, or expired (removing the expired entry).
        """
        with self._lock:
            key, session = self._active_session(session_token)
            if isinstance(session.scope, DatabaseViewerScope):
                return DatabaseSessionIdentity(session_id=key, scope=session.scope, launch=session.launch)
            return ViewerSessionIdentity(session_id=key, scope=session.scope, launch=session.launch)

    def resume(self, reference: str, session_token: str) -> ViewerSessionCredentials:
        """Recover the same launch's bearer without extending its original expiry.

        Raises:
            InvalidViewerSessionError: If the credential is expired, revoked, or belongs to another launch.
        """
        with self._lock:
            _, session = self._active_session(session_token)
            if session.launch_reference != reference:
                raise InvalidViewerSessionError("Invalid or expired viewer session")
            return ViewerSessionCredentials(
                token=session_token, expires_at=session.expires_at, launch_reference=reference
            )

    def revoke(self, session_token: str) -> None:
        """Forget one bearer credential when its viewer session closes."""
        with self._lock:
            self._sessions.pop(_token_digest(session_token), None)

    def _active_session(self, session_token: str) -> tuple[str, _ActiveSession]:
        """Look up and prune a session while the caller holds the store lock."""
        if not session_token or len(session_token) > 128:
            raise InvalidViewerSessionError("Invalid or expired viewer session")
        key = _token_digest(session_token)
        session = self._sessions.get(key)
        if session is None or self._wall_clock() >= session.expires_at:
            self._sessions.pop(key, None)
            raise InvalidViewerSessionError("Invalid or expired viewer session")
        return key, session

    def _pending_launch(self, nonce: str, expiration: int, now: float) -> _PendingLaunch:
        """Check expiry under the lock and remove expired launches."""
        pending = self._pending.get(nonce)
        if pending is None or pending.expires_at != expiration:
            raise InvalidLaunchTicketError("Invalid or expired viewer launch")
        if now >= pending.expires_at:
            self._pending.pop(nonce, None)
            raise InvalidLaunchTicketError("Invalid or expired viewer launch")
        return pending

    def _validated_ticket(self, ticket: str) -> tuple[str, int]:
        """Check ticket shape and signature before looking up its stored expiry."""
        parts = ticket.split(".") if len(ticket) <= 256 else []
        if len(parts) != 4:
            raise InvalidLaunchTicketError("Invalid or expired viewer launch")
        version, nonce, expiration, signature = parts
        if (
            version != "v1"
            or re.fullmatch(r"[A-Za-z0-9_-]{32}", nonce) is None
            or not expiration.isascii()
            or not expiration.isdecimal()
            or len(expiration) > 12
            or re.fullmatch(r"[0-9a-f]{64}", signature) is None
        ):
            raise InvalidLaunchTicketError("Invalid or expired viewer launch")
        signed_part = f"{version}.{nonce}.{expiration}"
        expected = hmac.new(self._key, signed_part.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise InvalidLaunchTicketError("Invalid or expired viewer launch")
        return nonce, int(expiration)


def launch_reference(ticket: str) -> str:
    """Return the 64-hex SHA-256 digest of `ticket` to scope recovery cookies without exposing it."""
    return _token_digest(ticket)


def _prune_expired[Credential: _PendingLaunch | _ActiveSession](cache: TTLCache[str, Credential], now: float) -> None:
    """Drop entries expired by wall time or the cache's monotonic timer."""
    cache.expire()
    for key, credential in tuple(cache.items()):
        if now >= credential.expires_at:
            cache.pop(key, None)


def _token_digest(token: str) -> str:
    """Store a digest rather than the bearer token as a cache key."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
