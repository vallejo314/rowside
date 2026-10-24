"""Rotate queued database requests across viewers."""

from collections import deque
from collections.abc import Collection
from typing import Literal

from rowside.worker.db_protocol import DatabaseWorkerRequest

MAX_PENDING_REQUESTS = 40
MAX_PENDING_PER_VIEWER = 2


class FairRequestQueue:
    """Hold pending requests under the owning engine's lock."""

    def __init__(self) -> None:
        """Track each viewer's queue and place in the rotation."""
        self._pending: dict[str, deque[DatabaseWorkerRequest]] = {}
        self._turns: deque[str] = deque()

    def admit(self, request: DatabaseWorkerRequest, active_ids: Collection[str]) -> Literal["full", "duplicate"] | None:
        """Enqueue a request or return the reason it cannot be admitted."""
        queued = sum(len(queue) for queue in self._pending.values())
        queue = self._pending.get(request.viewer_key)
        if queued >= MAX_PENDING_REQUESTS or (queue is not None and len(queue) >= MAX_PENDING_PER_VIEWER):
            return "full"
        if request.request_id in active_ids or any(
            request.request_id == pending.request_id for items in self._pending.values() for pending in items
        ):
            return "duplicate"
        if queue is None:
            queue = deque()
            self._pending[request.viewer_key] = queue
            self._turns.append(request.viewer_key)
        queue.append(request)
        return None

    def cancel(self, request_id: str) -> bool:
        """Remove a queued request without affecting active work."""
        for viewer_key, queue in tuple(self._pending.items()):
            for request in tuple(queue):
                if request.request_id == request_id:
                    queue.remove(request)
                    if not queue:
                        del self._pending[viewer_key]
                        self._turns.remove(viewer_key)
                    return True
        return False

    def pop_next(self, active_viewers: Collection[str]) -> DatabaseWorkerRequest | None:
        """Take the next request from a viewer without an active job."""
        selected: str | None = None
        for _ in range(len(self._turns)):
            viewer_key = self._turns[0]
            self._turns.rotate(-1)
            if viewer_key not in active_viewers:
                selected = viewer_key
                break
        if selected is None:
            return None
        queue = self._pending[selected]
        request = queue.popleft()
        if not queue:
            del self._pending[selected]
            self._turns.remove(selected)
        return request

    def drain(self) -> tuple[DatabaseWorkerRequest, ...]:
        """Remove every queued request during worker shutdown."""
        requests = tuple(request for queue in self._pending.values() for request in queue)
        self._pending.clear()
        self._turns.clear()
        return requests
