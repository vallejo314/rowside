"""Fair round-robin request queue and pending limits for database workers.

Provides `FairRequestQueue`, `MAX_PENDING_REQUESTS` (40), and
`MAX_PENDING_PER_VIEWER` (2), rotating viewers so one busy user cannot starve
others inside a shared resource worker.
"""

from collections import deque
from collections.abc import Collection
from typing import Literal

from rowside.worker.db_protocol import DatabaseWorkerRequest

MAX_PENDING_REQUESTS = 40
MAX_PENDING_PER_VIEWER = 2


class FairRequestQueue:
    """Per-viewer FIFO queues rotated round-robin; caller must hold the engine lock."""

    def __init__(self) -> None:
        """Initialize empty per-viewer queues and rotation order."""
        self._pending: dict[str, deque[DatabaseWorkerRequest]] = {}
        self._turns: deque[str] = deque()

    def admit(self, request: DatabaseWorkerRequest, active_ids: Collection[str]) -> Literal["full", "duplicate"] | None:
        """Enqueue `request` or return `"full"` / `"duplicate"` without modifying the queue.

        Checks total (`MAX_PENDING_REQUESTS`) and per-viewer
        (`MAX_PENDING_PER_VIEWER`) capacity before checking `request_id`
        uniqueness across `active_ids` and queued items.
        """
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
        """Remove a queued request by `request_id` and return `True` if found.

        Prunes empty viewer queues from the rotation and does not touch active
        jobs.
        """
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
        """Pop the oldest queued request from the next viewer not in `active_viewers`.

        Rotates viewer turns so each viewer runs at most one active job at a
        time; returns `None` when no eligible viewer has queued work.
        """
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
        """Clear all queues and return every pending request for shutdown cancellation."""
        requests = tuple(request for queue in self._pending.values() for request in queue)
        self._pending.clear()
        self._turns.clear()
        return requests
