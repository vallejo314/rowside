"""Hold bounded CSV exports behind short-lived, single-use download links."""

import hashlib
import re
import secrets
from collections.abc import Callable
from threading import Lock
from time import monotonic

from cachetools import TTLCache
from pydantic import BaseModel, ConfigDict, Field

from slack_parquet_viewer.domain.query_session import MAX_CSV_EXPORT_BYTES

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


class CsvDownloadTickets:
    """Keep up to eight prepared exports in memory for two minutes."""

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
        self._pending: TTLCache[str, bytes] = TTLCache(maxsize=max_pending, ttl=ttl_seconds, timer=clock)
        self._lock = Lock()

    def issue(self, content: str) -> str:
        """Store one bounded CSV and return its opaque download ticket."""
        payload = content.encode("utf-8")
        if len(payload) > MAX_CSV_EXPORT_BYTES:
            raise ValueError("CSV export exceeds the byte limit")
        with self._lock:
            if len(self._pending) >= self._pending.maxsize:
                raise CsvDownloadCapacityError("Too many pending CSV downloads")
            ticket = secrets.token_urlsafe(32)
            while self._digest(ticket) in self._pending:
                ticket = secrets.token_urlsafe(32)
            self._pending[self._digest(ticket)] = payload
            return ticket

    def consume(self, ticket: str) -> bytes:
        """Return the CSV once and remove it from the pending store."""
        if _TICKET_PATTERN.fullmatch(ticket) is None:
            raise InvalidCsvDownload("Invalid or expired CSV download")
        with self._lock:
            payload = self._pending.pop(self._digest(ticket), None)
        if payload is None:
            raise InvalidCsvDownload("Invalid or expired CSV download")
        return payload

    @staticmethod
    def _digest(ticket: str) -> str:
        """Store only a SHA-256 digest of each ticket."""
        return hashlib.sha256(ticket.encode("ascii")).hexdigest()
