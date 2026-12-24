"""Two-phase shared-view publisher (`ViewSharing`, `ViewPublisher`, `PublicationError`).

Connects `viewer_state.api` (HTTP routes), `ViewerStateStore` (reservations and
revisions), and Slack/demo thread replies so network calls run outside the
DuckDB lock and slow Slack requests don't block other reads or writes.
"""

import asyncio
from dataclasses import dataclass, field
from typing import Protocol
from weakref import WeakValueDictionary

from rowside.async_cleanup import complete_cleanup
from rowside.domain.saved_view import SavedView, ShareViewRequest, UpdateSharedViewRequest
from rowside.domain.viewer_launch import SlackThread, ViewMessage
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.store import ViewerStateStore


class PublicationError(ValueError):
    """Raised when posting a shared view fails, recording whether retrying is safe.

    Attributes:
        uncertain: `True` if the message may have reached Slack (for example, a
            timeout or failed local confirmation), so retrying risks a duplicate
            post. `False` if Slack rejected the request before posting.
    """

    def __init__(self, message: str, *, uncertain: bool) -> None:
        """Store the user-facing message and whether the post outcome is uncertain."""
        super().__init__(message)
        self.uncertain = uncertain


class ViewPublisher(Protocol):
    """Interface for posting and renaming shared-view replies in a thread."""

    async def post(self, view: SavedView, thread: SlackThread, operation_id: str) -> ViewMessage:
        """Post one reply into `thread` for a reserved publication.

        Raises `PublicationError(uncertain=False)` on pre-post rejection, or
        `PublicationError(uncertain=True)` when delivery status is unknown.
        """

    async def rename(self, view: SavedView, message: ViewMessage) -> None:
        """Update the display text on an existing shared-view reply."""


@dataclass
class _ReplyUpdate:
    """Track successful reply refreshes while updates overlap."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    confirmed: tuple[int, ViewMessage] | None = None


class ViewSharing:
    """Keep DuckDB share state and Slack thread replies in sync.

    `share` reserves a name in DuckDB, posts to Slack outside the DB lock, then
    confirms or marks the attempt failed/unknown. `update` saves the new
    revision first, then serializes per-view reply renames so overlapping edits
    don't leave an older title on the thread card.
    """

    def __init__(self, store: ViewerStateStore, publisher: ViewPublisher) -> None:
        """Bind the metadata store and reply publisher."""
        self._store = store
        self._publisher = publisher
        self._reply_updates: WeakValueDictionary[tuple[str, str, str], _ReplyUpdate] = WeakValueDictionary()

    async def share(self, scope: ViewerScope, request: ShareViewRequest, thread: SlackThread) -> SavedView:
        """Share a private view revision into `thread`, or return the already-posted view.

        Each database step runs under `complete_cleanup` so caller cancellation
        doesn't leave store state half-updated, while the remote `post` call
        itself stays cancellable:

        1. Reserve `operation_id` and the shared name in DuckDB. If this
           `operation_id` already posted, return the existing view without
           posting again. If cancelled before posting starts, release the
           reservation (`uncertain=False`).
        2. Call `publisher.post` outside the DB lock. On `PublicationError`,
           record `fail_share(..., uncertain=error.uncertain)`. On any other
           `BaseException` (including cancellation mid-post), record
           `uncertain=True` so the name stays reserved against duplicate posts.
        3. Call `finish_share` to mark the view published. If saving that
           confirmation fails after Slack already replied, raise
           `PublicationError(uncertain=True)`.

        Raises:
            PublicationError: If posting fails or local confirmation fails after
                a successful post.
            StateNotFoundError: If the private view doesn't exist.
            StateDeletedError: If an already-confirmed share for `operation_id`
                was later deleted.
            StateConflictError: On stale private revision, duplicate shared
                name, conflicting `operation_id` reuse, or an unresolved
                (`'posting'`/`'unknown'`) prior attempt.
            StateCapacityError: If shared-view or unresolved-share limits are
                hit.
            StateStoreClosedError: If the store closes during steps 1 or 2.
            StateDataError: If persisted rows fail validation during steps 1
                or 2.
        """
        reservation = asyncio.create_task(self._store.reserve_share(scope, request, thread))
        try:
            reserved = await complete_cleanup(reservation)
        except asyncio.CancelledError:
            if not reservation.cancelled() and reservation.exception() is None:
                reserved = reservation.result()
                if reserved.message is None:
                    await complete_cleanup(
                        asyncio.create_task(self._store.fail_share(scope, request.operation_id, uncertain=False))
                    )
            raise
        if reserved.message is not None:
            return reserved.view
        try:
            message = await self._publisher.post(reserved.view, thread, request.operation_id)
        except PublicationError as error:
            await complete_cleanup(
                asyncio.create_task(self._store.fail_share(scope, request.operation_id, uncertain=error.uncertain))
            )
            raise
        except BaseException:
            await complete_cleanup(
                asyncio.create_task(self._store.fail_share(scope, request.operation_id, uncertain=True))
            )
            raise
        try:
            return await complete_cleanup(
                asyncio.create_task(self._store.finish_share(scope, request.operation_id, message))
            )
        except Exception as error:
            raise PublicationError(
                "The reply may have posted, but its confirmation could not be saved. Check the thread.", uncertain=True
            ) from error

    async def update(self, scope: ViewerScope, request: UpdateSharedViewRequest) -> SavedView:
        """Save a shared-view update and best-effort refresh its Slack reply.

        Runs under `complete_cleanup` so caller cancellation won't abort an
        in-flight save or rename. Concurrent updates to the same view take turns
        renaming the reply and skip the call if `(revision, message)` was
        already confirmed, or if the view was deleted in the meantime. If the
        save succeeds but renaming fails, returns the saved view with
        `reply_warning` set instead of raising.
        """
        return await complete_cleanup(asyncio.create_task(self._update(scope, request)))

    async def _update(self, scope: ViewerScope, request: UpdateSharedViewRequest) -> SavedView:
        updated = await self._store.update_shared(scope, request)
        key = (scope.team_id, scope.file_id, updated.id)
        reply = self._reply_updates.setdefault(key, _ReplyUpdate())
        async with reply.lock:
            try:
                latest = await self._store.get_shared(scope, updated.id)
                if latest.view is None:
                    return updated
                message = await self._store.shared_message(scope, updated.id)
                if message is None:
                    raise ValueError("Shared reply is unavailable")
                identity = (latest.view.revision, message)
                if reply.confirmed == identity:
                    return updated
                await self._publisher.rename(latest.view, message)
            except Exception:
                return updated.model_copy(
                    update={
                        "reply_warning": (
                            "View saved, but its Slack reply could not be updated. Update again to retry."
                        )
                    }
                )
            reply.confirmed = identity
        return updated
