"""Resource-scoped database worker supervisor and idle-expiry settings.

Defines `DatabaseWorkerSupervisor` and `DATABASE_WORKER_IDLE_SECONDS` (600).
Shares one `DatabaseContainerSession` per configured `resource_id` across
authorized viewers, starting workers on demand and reaping idle or failed
sessions.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from rowside.async_cleanup import complete_cleanup
from rowside.domain.db_resource import DatabaseResource, DatabaseResourceRegistry
from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.container.runtime import DEFAULT_PG_WORKER_IMAGE, DEFAULT_STARROCKS_WORKER_IMAGE
from rowside.worker.db_container import DatabaseContainerSession
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerResponse

DATABASE_WORKER_IDLE_SECONDS = 600
_LOGGER = logging.getLogger(__name__)


@dataclass
class _Managed:
    session: DatabaseContainerSession
    last_used: float


class DatabaseWorkerSupervisor:
    """Start, reuse, cancel, and reap one container worker per registered database resource.

    Only `resource_id` values present in `registry` can launch a worker.
    Selects `image` for PostgreSQL resources and `starrocks_image` for
    StarRocks resources unless the caller passes `session_factory`.
    """

    def __init__(
        self,
        registry: DatabaseResourceRegistry,
        *,
        root: Path,
        image: str = DEFAULT_PG_WORKER_IMAGE,
        starrocks_image: str = DEFAULT_STARROCKS_WORKER_IMAGE,
        limits: WorkerLimits | None = None,
        session_factory: Callable[[DatabaseResource], DatabaseContainerSession] | None = None,
    ) -> None:
        """Bind the resource registry, secret-file root, and worker image defaults."""
        self._registry = registry
        self._factory = session_factory or (
            lambda resource: DatabaseContainerSession(
                resource,
                root=root,
                image=image if resource.kind == "postgres" else starrocks_image,
                limits=limits,
            )
        )
        self._sessions: dict[str, _Managed] = {}
        self._lock = asyncio.Lock()

    async def execute(self, resource_id: str, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        """Run `request` on the worker for `resource_id`, starting one if needed.

        Raises `LookupError` if `resource_id` is not registered. If an earlier
        session stopped, closes and replaces it before running. Failed or
        cancelled startups run `session.close()` under `complete_cleanup` and
        drop the entry only if cleanup succeeds. Never replays `request` after
        a worker failure.
        """
        entry = await self._get(resource_id)
        response = await entry.session.request(request)
        entry.last_used = monotonic()
        return response

    async def cancel(self, resource_id: str, request_id: str) -> None:
        """Forward a cancellation for `request_id` to `resource_id`'s session if one exists."""
        entry = self._sessions.get(resource_id)
        if entry is not None:
            await entry.session.cancel(request_id)

    async def reap_idle(self) -> None:
        """Close idle or stopped workers with no active requests.

        Selects sessions with `active_count == 0` that are either not running
        or idle for at least `DATABASE_WORKER_IDLE_SECONDS` (600s). Failed
        sessions stay registered for retry; raises the error directly for one
        failure or an `ExceptionGroup` for multiple.
        """
        async with self._lock:
            expired = tuple(
                (resource_id, entry)
                for resource_id, entry in self._sessions.items()
                if entry.session.active_count == 0
                and (not entry.session.is_running or monotonic() - entry.last_used >= DATABASE_WORKER_IDLE_SECONDS)
            )
            await self._close_entries(expired)

    async def close_all(self) -> None:
        """Close every registered database worker under `complete_cleanup`.

        Failed sessions stay registered for retry; raises the error directly
        for one failure or an `ExceptionGroup` for multiple.
        """
        await complete_cleanup(asyncio.create_task(self._close_all()))

    async def _close_all(self) -> None:
        async with self._lock:
            await self._close_entries(tuple(self._sessions.items()))

    async def _close_entries(self, entries: tuple[tuple[str, _Managed], ...]) -> None:
        """Attempt cleanup for every selected session and retain failed removals for retry."""
        errors: list[Exception] = []
        for resource_id, entry in entries:
            try:
                await entry.session.close()
            except Exception as error:
                errors.append(error)
            else:
                self._sessions.pop(resource_id, None)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise ExceptionGroup("Could not close database workers", errors)

    async def _get(self, resource_id: str) -> _Managed:
        async with self._lock:
            resource = next((item for item in self._registry.resources if item.id == resource_id), None)
            if resource is None:
                raise LookupError("Database resource is unavailable")
            entry = self._sessions.get(resource_id)
            if entry is not None and entry.session.is_running:
                entry.last_used = monotonic()
                return entry
            if entry is not None:
                await entry.session.close()
                self._sessions.pop(resource_id)
            session = self._factory(resource)
            entry = _Managed(session=session, last_used=monotonic())
            self._sessions[resource_id] = entry
            try:
                await session.start()
            except BaseException:
                cleanup = asyncio.create_task(session.close())
                try:
                    await complete_cleanup(cleanup)
                except Exception:
                    _LOGGER.exception("Could not clean up failed database worker %s", resource_id)
                finally:
                    if cleanup.done() and not cleanup.cancelled() and cleanup.exception() is None:
                        self._sessions.pop(resource_id)
                raise
            return entry
