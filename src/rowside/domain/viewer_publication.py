"""Per-launch asynchronous selection and query fencer (`ViewerPublication`, `ViewerOperationSupersededError`).

Prevents stale workbook selections, SQL queries, or saved-view applies from
overwriting newer state or reactivating downloads for the same viewer card.
"""

from dataclasses import dataclass
from threading import Lock

from cachetools import TTLCache

from rowside.domain.workbook import WorkbookError


class ViewerOperationSupersededError(RuntimeError):
    """Report a response replaced by a newer query or dataset selection."""


class ViewerPublication:
    """Thread-safe per-owner attempt fencer backed by a 2,048-entry, 1,200 s TTL cache.

    Tracks the committed `dataset_id`, latest selection attempt, and latest
    query attempt separately for each card `owner`. Publishing a selection
    commits `dataset_id` and clears any pending query attempt; `begin_view` /
    `publish_view` fences both selection and query slots together. All
    `publish_*` methods raise `ViewerOperationSupersededError` if the owner
    entry expired, was evicted for capacity, or was superseded.
    """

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
        """Commit `dataset_id` if `attempt` is still the latest selection, superseding pending queries."""
        with self._lock:
            state = self._entries.get(owner)
            if state is None or state.selection_attempt is not attempt:
                raise ViewerOperationSupersededError("Selection was replaced; retry")
            state.dataset_id = dataset_id
            state.query_attempt = None
            self._entries[owner] = state

    def begin_query(self, owner: str, dataset_id: str | None) -> object:
        """Verify `dataset_id` matches the card's committed selection and register a new query attempt.

        Raises:
            WorkbookError: With reason `"expired_dataset"` if `dataset_id` does
                not match the committed selection.
        """
        with self._lock:
            state = self._entries.get(owner) or _ViewerState()
            if state.dataset_id != dataset_id:
                raise WorkbookError("expired_dataset", "Workbook selection changed or expired; choose it again")
            attempt = object()
            state.query_attempt = attempt
            self._entries[owner] = state
            return attempt

    def publish_query(self, owner: str, attempt: object) -> None:
        """Confirm `attempt` is still the latest query before activating its downloads.

        Superseded by a published selection or a newer query or view (not by an
        uncommitted `begin_selection()`).
        """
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
        """Commit `dataset_id` only if `attempt` still holds both selection and query slots."""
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
