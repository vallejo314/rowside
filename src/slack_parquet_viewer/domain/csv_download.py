"""Hold bounded CSV exports behind short-lived, single-use download links."""

import hashlib
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic

from cachetools import TTLCache
from pydantic import BaseModel, ConfigDict, Field

from slack_parquet_viewer.domain.query_session import MAX_CSV_EXPORT_BYTES
from slack_parquet_viewer.domain.viewer_scope import ViewerScope

DEFAULT_CSV_DOWNLOAD_TTL_SECONDS = 120
DEFAULT_MAX_PENDING_CSV_DOWNLOADS = 8
_TICKET_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


class CsvExportLink(BaseModel):
    """Give the viewer a path to one prepared CSV download."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    download_path: str = Field(min_length=1)


class InvalidCsvDownload(ValueError):
    """Report a missing, expired, or already-used CSV link."""


class CsvDownloadCapacityError(RuntimeError):
    """Report that all pending CSV download slots are occupied."""


class CsvExportSuperseded(RuntimeError):
    """Report an export replaced by a new query or a newer export."""


@dataclass(frozen=True)
class _PendingCsv:
    """Associate one prepared file with its viewer and SQL result."""

    scope: ViewerScope | None
    result_id: str
    content: bytes = field(repr=False)


class CsvDownloadTickets:
    """Keep prepared exports in a bounded, expiring memory cache."""

    def __init__(
        self,
        *,
        ttl_seconds: int = DEFAULT_CSV_DOWNLOAD_TTL_SECONDS,
        max_pending: int = DEFAULT_MAX_PENDING_CSV_DOWNLOADS,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        """Configure the lifetime and number of pending downloads."""
        if ttl_seconds < 1 or max_pending < 1:
            raise ValueError("CSV download limits must be positive")
        self._pending: TTLCache[str, _PendingCsv] = TTLCache(maxsize=max_pending, ttl=ttl_seconds, timer=clock)
        self._active_exports: dict[ViewerScope | None, object] = {}
        self._lock = Lock()

    def begin_export(self, scope: ViewerScope | None) -> object:
        """Revoke this viewer's old links and identify the latest export attempt."""
        attempt = object()
        with self._lock:
            self._remove_scope(scope)
            self._active_exports[scope] = attempt
        return attempt

    def issue(self, content: str, *, result_id: str, scope: ViewerScope | None, attempt: object) -> str:
        """Issue a link only if this export is still the viewer's latest attempt."""
        payload = content.encode("utf-8")
        if len(payload) > MAX_CSV_EXPORT_BYTES:
            raise ValueError("CSV export exceeds the byte limit")
        with self._lock:
            if self._active_exports.get(scope) is not attempt:
                raise CsvExportSuperseded("CSV export was replaced by a newer query or export")
            if len(self._pending) >= self._pending.maxsize:
                raise CsvDownloadCapacityError("Too many pending CSV downloads")
            ticket = secrets.token_urlsafe(32)
            digest = self._digest(ticket)
            while digest in self._pending:
                ticket = secrets.token_urlsafe(32)
                digest = self._digest(ticket)
            self._pending[digest] = _PendingCsv(scope=scope, result_id=result_id, content=payload)
            return ticket

    def cancel_export(self, scope: ViewerScope | None, attempt: object) -> None:
        """Forget a completed or failed attempt if it is still current."""
        with self._lock:
            if self._active_exports.get(scope) is attempt:
                del self._active_exports[scope]

    def consume(self, ticket: str) -> tuple[str, bytes]:
        """Return the result ID and CSV once, then remove the pending link."""
        if _TICKET_PATTERN.fullmatch(ticket) is None:
            raise InvalidCsvDownload("Invalid or expired CSV download")
        with self._lock:
            pending = self._pending.pop(self._digest(ticket), None)
        if pending is None:
            raise InvalidCsvDownload("Invalid or expired CSV download")
        return pending.result_id, pending.content

    def invalidate_scope(self, scope: ViewerScope | None) -> None:
        """Revoke prepared links after this viewer runs a new query."""
        with self._lock:
            self._active_exports.pop(scope, None)
            self._remove_scope(scope)

    def _remove_scope(self, scope: ViewerScope | None) -> None:
        """Remove links owned by one viewer scope."""
        for digest, pending in tuple(self._pending.items()):
            if pending.scope == scope:
                del self._pending[digest]

    @staticmethod
    def _digest(ticket: str) -> str:
        """Store only a SHA-256 digest of each ticket."""
        return hashlib.sha256(ticket.encode("ascii")).hexdigest()
