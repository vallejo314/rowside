"""Single-use, byte-bounded export download ticket cache and link models.

Holds prepared export bytes in memory behind expiring, SHA-256-digested
single-use tickets scoped to each viewer launch's active result.
"""

import hashlib
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic

from cachetools import LRUCache, TTLCache
from pydantic import BaseModel, ConfigDict, Field

from rowside.domain.export import DEFAULT_PENDING_EXPORT_MIB, ExportFormat
from rowside.domain.worker_limits import DEFAULT_MAX_EXPORT_MIB, MIB

DEFAULT_EXPORT_DOWNLOAD_TTL_SECONDS = 120
DEFAULT_MAX_PENDING_EXPORT_DOWNLOADS = 8
DEFAULT_MAX_ACTIVE_RESULTS = 4096
_TICKET_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


class ExportLink(BaseModel):
    """Give the viewer a path to one prepared download."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    download_path: str = Field(min_length=1)
    expires_in_seconds: int = Field(default=DEFAULT_EXPORT_DOWNLOAD_TTL_SECONDS, ge=1)


class InvalidExportDownloadError(ValueError):
    """Report a missing, expired, or already-used export link."""


class ExportDownloadCapacityError(RuntimeError):
    """Report that all pending download slots are occupied."""


class ExportSupersededError(RuntimeError):
    """Report an export replaced by a new query or a newer export."""


class ExportTooLargeError(ValueError):
    """Report export content that exceeds the configured file size."""


@dataclass(frozen=True)
class _PendingExport:
    """Associate one prepared file with its viewer and SQL result."""

    owner: str
    result_id: str
    format: ExportFormat
    content: bytes = field(repr=False)


class ExportDownloadTickets:
    """Thread-safe, expiring memory cache of single-use export download tickets.

    Tracks up to `DEFAULT_MAX_ACTIVE_RESULTS` (4,096) viewer owners' active
    result IDs, stores only SHA-256 digests of 43-character URL-safe tickets,
    and bounds both total pending slot count (`max_pending`) and aggregate
    in-flight plus ready bytes (`max_pending_bytes`). Activating a new result
    (`activate_result()`), clearing a result (`clear_result()`), or beginning a
    new export (`prepare()`) revokes that owner's earlier pending links and
    supersedes any in-flight export.
    """

    def __init__(
        self,
        *,
        ttl_seconds: int = DEFAULT_EXPORT_DOWNLOAD_TTL_SECONDS,
        max_pending: int = DEFAULT_MAX_PENDING_EXPORT_DOWNLOADS,
        max_export_bytes: int = DEFAULT_MAX_EXPORT_MIB * MIB,
        max_pending_bytes: int = DEFAULT_PENDING_EXPORT_MIB * MIB,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        """Configure TTL, slot, single-export, and total pending byte budgets.

        Raises:
            ValueError: If any limit is below 1 or `max_pending_bytes < max_export_bytes`.
        """
        if ttl_seconds < 1 or max_pending < 1 or max_export_bytes < 1 or max_pending_bytes < max_export_bytes:
            raise ValueError("Export download limits must be positive")
        self._max_export_bytes = max_export_bytes
        self._ttl_seconds = ttl_seconds
        self._max_pending_bytes = max_pending_bytes
        self._pending: TTLCache[str, _PendingExport] = TTLCache(maxsize=max_pending, ttl=ttl_seconds, timer=clock)
        self._active_results: LRUCache[str, str] = LRUCache(maxsize=DEFAULT_MAX_ACTIVE_RESULTS)
        self._active_exports: dict[str, object] = {}
        self._reservations: dict[object, int] = {}
        self._lock = Lock()

    def activate_result(self, owner: str, result_id: str) -> None:
        """Replace one viewer launch's query result and revoke its old links."""
        with self._lock:
            self._active_results[owner] = result_id
            self._active_exports.pop(owner, None)
            self._remove_owner(owner)

    def clear_result(self, owner: str) -> None:
        """Revoke a card's downloads after its dataset changes successfully."""
        with self._lock:
            self._active_results.pop(owner, None)
            self._active_exports.pop(owner, None)
            self._remove_owner(owner)

    async def prepare(
        self,
        owner: str,
        result_id: str,
        format: ExportFormat,
        produce: Callable[[], Awaitable[bytes]],
    ) -> str:
        """Run `produce` while `owner`'s `result_id` and attempt remain active, returning a one-time ticket.

        Reserves `max_export_bytes` before awaiting `produce` and releases the
        reservation in `finally`.

        Raises:
            ExportSupersededError: If `result_id` is not `owner`'s active
                result or a newer query/export supersedes this attempt.
            ExportDownloadCapacityError: If pending/in-flight slots or memory
                budgets are exhausted.
            ExportTooLargeError: If `produce` returns more than `max_export_bytes`.
        """
        attempt = self._begin_export(owner, result_id)
        try:
            content = await produce()
            return self._issue(content, format=format, result_id=result_id, owner=owner, attempt=attempt)
        finally:
            self._cancel_export(owner, attempt)

    def consume(self, ticket: str, *, format: ExportFormat) -> tuple[str, bytes]:
        """Consume `ticket` once for `format` and return `(result_id, content)`.

        Raises:
            InvalidExportDownloadError: If `ticket` is malformed, unknown,
                expired, already consumed, or belongs to a different `format`.
        """
        if _TICKET_PATTERN.fullmatch(ticket) is None:
            raise InvalidExportDownloadError("Invalid or expired export download")
        with self._lock:
            digest = self._digest(ticket)
            pending = self._pending.get(digest)
            if pending is None or pending.format != format:
                raise InvalidExportDownloadError("Invalid or expired export download")
            del self._pending[digest]
        return pending.result_id, pending.content

    @property
    def ttl_seconds(self) -> int:
        """Return the lifetime advertised with each prepared link."""
        return self._ttl_seconds

    def _begin_export(self, owner: str, result_id: str) -> object:
        """Start an export only for this viewer launch's active result."""
        attempt = object()
        with self._lock:
            if self._active_results.get(owner) != result_id:
                raise ExportSupersededError("Query result was replaced; run it again")
            other_pending = tuple(item for item in self._pending.values() if item.owner != owner)
            if len(other_pending) + len(self._reservations) >= self._pending.maxsize:
                raise ExportDownloadCapacityError("Too many pending or in-flight downloads")
            reserved_bytes = sum(self._reservations.values())
            ready_bytes = sum(len(item.content) for item in other_pending)
            if ready_bytes + reserved_bytes + self._max_export_bytes > self._max_pending_bytes:
                raise ExportDownloadCapacityError("Pending downloads exceed the memory limit")
            self._remove_owner(owner)
            self._active_exports[owner] = attempt
            self._reservations[attempt] = self._max_export_bytes
        return attempt

    def _issue(self, content: bytes, *, format: ExportFormat, result_id: str, owner: str, attempt: object) -> str:
        """Issue a link only if this export is still the viewer's latest attempt."""
        if len(content) > self._max_export_bytes:
            raise ExportTooLargeError("Export exceeds the configured size limit")
        with self._lock:
            if self._active_results.get(owner) != result_id or self._active_exports.get(owner) is not attempt:
                raise ExportSupersededError("Export was replaced by a newer query or export")
            if len(self._pending) >= self._pending.maxsize:
                raise ExportDownloadCapacityError("Too many pending downloads")
            reserved_other = sum(self._reservations.values()) - self._reservations[attempt]
            if (
                sum(len(item.content) for item in self._pending.values()) + reserved_other + len(content)
                > self._max_pending_bytes
            ):
                raise ExportDownloadCapacityError("Pending downloads exceed the memory limit")
            ticket = secrets.token_urlsafe(32)
            digest = self._digest(ticket)
            while digest in self._pending:
                ticket = secrets.token_urlsafe(32)
                digest = self._digest(ticket)
            self._pending[digest] = _PendingExport(owner=owner, result_id=result_id, format=format, content=content)
            del self._reservations[attempt]
            return ticket

    def _cancel_export(self, owner: str, attempt: object) -> None:
        """Forget a completed or failed attempt if it is still current."""
        with self._lock:
            self._reservations.pop(attempt, None)
            if self._active_exports.get(owner) is attempt:
                del self._active_exports[owner]

    def _remove_owner(self, owner: str) -> None:
        """Remove links belonging to one viewer launch."""
        for digest, pending in tuple(self._pending.items()):
            if pending.owner == owner:
                del self._pending[digest]

    @staticmethod
    def _digest(ticket: str) -> str:
        """Store only a SHA-256 digest of each ticket."""
        return hashlib.sha256(ticket.encode("ascii")).hexdigest()
