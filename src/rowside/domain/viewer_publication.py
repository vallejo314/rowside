"""Fence asynchronous query publication within each viewer launch."""

from dataclasses import dataclass
from threading import Lock

from cachetools import TTLCache

from rowside.domain.workbook import WorkbookError


class ViewerOperationSupersededError(RuntimeError):
    """Report a response replaced by a newer query or dataset selection."""


class ViewerPublication:
    """Keep selection and query attempts separate for each card."""

    def __init__(self) -> None:
        """Bound launch state independently of the shared source workers."""
        self._entries: TTLCache[str, _ViewerState] = TTLCache(maxsize=2048, ttl=1200)
        self._lock = Lock()

    def begin_selection(self, owner: str) -> object:
        """Register a candidate without discarding the last successful selection."""
        with self._lock:
            state = self._entries.get(owner) or _ViewerState()
            attempt = object()
            state.selection_attempt = attempt
            self._entries[owner] = state
            return attempt

    def publish_selection(self, owner: str, attempt: object, dataset_id: str) -> None:
        """Commit only the newest candidate and supersede pending queries."""
        with self._lock:
            state = self._entries.get(owner)
            if state is None or state.selection_attempt is not attempt:
                raise ViewerOperationSupersededError("Selection was replaced; retry")
            state.dataset_id = dataset_id
            state.query_attempt = None
            self._entries[owner] = state

    def begin_query(self, owner: str, dataset_id: str | None) -> object:
        """Require the card's committed selection before starting a query."""
        with self._lock:
            state = self._entries.get(owner) or _ViewerState()
            if state.dataset_id != dataset_id:
                raise WorkbookError("expired_dataset", "Workbook selection changed or expired; choose it again")
            attempt = object()
            state.query_attempt = attempt
            self._entries[owner] = state
            return attempt

    def publish_query(self, owner: str, attempt: object) -> None:
        """Reject late results before they can reactivate downloads."""
        with self._lock:
            state = self._entries.get(owner)
            if state is None or state.query_attempt is not attempt:
                raise ViewerOperationSupersededError("Query was replaced; run it again")
            self._entries[owner] = state

    def begin_view(self, owner: str) -> object:
        """Reserve a complete replacement while retaining the working selection."""
        with self._lock:
            state = self._entries.get(owner) or _ViewerState()
            attempt = object()
            state.selection_attempt = attempt
            state.query_attempt = attempt
            self._entries[owner] = state
            return attempt

    def publish_view(self, owner: str, attempt: object, dataset_id: str | None) -> None:
        """Commit a complete view only if no newer query or selection replaced it."""
        with self._lock:
            state = self._entries.get(owner)
            if state is None or state.selection_attempt is not attempt or state.query_attempt is not attempt:
                raise ViewerOperationSupersededError("View was replaced; open it again")
            state.dataset_id = dataset_id
            self._entries[owner] = state


@dataclass
class _ViewerState:
    dataset_id: str | None = None
    selection_attempt: object | None = None
    query_attempt: object | None = None
