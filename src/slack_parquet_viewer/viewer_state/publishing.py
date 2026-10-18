"""Publish shared definitions while making Slack calls outside the database lock."""

import asyncio
from typing import Protocol
from weakref import WeakValueDictionary

from slack_parquet_viewer.domain.saved_view import SavedView, ShareViewRequest, UpdateSharedViewRequest
from slack_parquet_viewer.domain.viewer_launch import SlackThread, ViewMessage
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.viewer_state.store import ViewerStateStore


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


class ViewSharing:
    """Coordinate durable publication state with a Slack or demo publisher."""

    def __init__(self, store: ViewerStateStore, publisher: ViewPublisher) -> None:
        """Use the API's metadata owner and its configured message publisher."""
        self._store = store
        self._publisher = publisher
        self._reply_locks: WeakValueDictionary[tuple[str, str, str], asyncio.Lock] = WeakValueDictionary()

    async def share(self, scope: ViewerScope, request: ShareViewRequest, thread: SlackThread) -> SavedView:
        """Publish a private revision or return its confirmed result."""
        reserved = await self._store.reserve_share(scope, request, thread)
        if reserved.message is not None:
            return reserved.view
        try:
            message = await self._publisher.post(reserved.view, thread, request.operation_id)
        except PublicationError as error:
            await self._store.fail_share(scope, request.operation_id, uncertain=error.uncertain)
            raise
        except BaseException:
            await asyncio.shield(self._store.fail_share(scope, request.operation_id, uncertain=True))
            raise
        try:
            return await self._store.finish_share(scope, request.operation_id, message)
        except Exception as error:
            raise PublicationError(
                "The reply may have posted, but its confirmation could not be saved. Check the thread.", uncertain=True
            ) from error

    async def update(self, scope: ViewerScope, request: UpdateSharedViewRequest) -> SavedView:
        """Save shared changes, then refresh display text on the same reply."""
        updated = await self._store.update_shared(scope, request)
        key = (scope.team_id, scope.file_id, updated.id)
        lock = self._reply_locks.setdefault(key, asyncio.Lock())
        async with lock:
            latest = await self._store.get_shared(scope, updated.id)
            message = await self._store.shared_message(scope, updated.id)
            if message is not None and latest.view is not None:
                try:
                    await self._publisher.rename(latest.view, message)
                except Exception:
                    return updated.model_copy(
                        update={
                            "reply_warning": (
                                "View saved, but its Slack reply could not be updated. Update again to retry."
                            )
                        }
                    )
        return updated
