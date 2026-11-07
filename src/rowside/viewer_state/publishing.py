"""Publish shared definitions while making Slack calls outside the database lock."""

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
    """Report whether an unsuccessful post may already have reached Slack."""

    def __init__(self, message: str, *, uncertain: bool) -> None:
        """Retain the safe retry classification with the visible error."""
        super().__init__(message)
        self.uncertain = uncertain


class ViewPublisher(Protocol):
    """Post and update the app's own shared-view replies."""

    async def post(self, view: SavedView, thread: SlackThread, operation_id: str) -> ViewMessage:
        """Post one reply for a reserved publication."""

    async def rename(self, view: SavedView, message: ViewMessage) -> None:
        """Update display text on the existing reply."""


@dataclass
class _ReplyUpdate:
    """Track successful reply refreshes while updates overlap."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    confirmed: tuple[int, ViewMessage] | None = None


class ViewSharing:
    """Coordinate durable publication state with a Slack or demo publisher."""

    def __init__(self, store: ViewerStateStore, publisher: ViewPublisher) -> None:
        """Use the API's metadata owner and its configured message publisher."""
        self._store = store
        self._publisher = publisher
        self._reply_updates: WeakValueDictionary[tuple[str, str, str], _ReplyUpdate] = WeakValueDictionary()

    async def share(self, scope: ViewerScope, request: ShareViewRequest, thread: SlackThread) -> SavedView:
        """Publish a private revision or return its confirmed result.

        Caller cancellation waits for database bookkeeping. An unpublished
        reservation is released if cancellation arrives before posting starts;
        cancellation during posting leaves the outcome uncertain.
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
        """Finish an accepted update and its reply refresh before caller cancellation."""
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
