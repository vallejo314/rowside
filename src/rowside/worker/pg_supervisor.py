"""Keep one isolated worker per provisioned database resource."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from rowside.domain.db_resource import DatabaseResource, DatabaseResourceRegistry
from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.container.runtime import DEFAULT_PG_WORKER_IMAGE, DEFAULT_STARROCKS_WORKER_IMAGE
from rowside.worker.pg_container import DatabaseContainerSession
from rowside.worker.pg_protocol import PgWorkerRequest, PgWorkerResponse

PG_WORKER_IDLE_SECONDS = 600


@dataclass
class _Managed:
    session: DatabaseContainerSession
    last_used: float


class DatabaseWorkerSupervisor:
    """Resolve only registry IDs and share each resource worker across viewers."""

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
        """Configure worker launch from supervisor-owned profiles."""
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

    async def execute(self, resource_id: str, request: PgWorkerRequest) -> PgWorkerResponse:
        """Start or reuse the assigned resource worker, never replaying a request."""
        session = await self._get(resource_id)
        response = await session.request(request)
        self._sessions[resource_id].last_used = monotonic()
        return response

    async def cancel(self, resource_id: str, request_id: str) -> None:
        """Cancel only a live request on a registered worker."""
        entry = self._sessions.get(resource_id)
        if entry is not None:
            await entry.session.cancel(request_id)

    async def reap_idle(self) -> None:
        """Remove idle or failed resource workers without interrupting active jobs."""
        async with self._lock:
            for resource_id, entry in tuple(self._sessions.items()):
                if entry.session.active_count == 0 and (
                    not entry.session.is_running or monotonic() - entry.last_used >= PG_WORKER_IDLE_SECONDS
                ):
                    await entry.session.close()
                    del self._sessions[resource_id]

    async def close_all(self) -> None:
        """Release resource workers when the supervisor itself stops."""
        async with self._lock:
            for entry in self._sessions.values():
                await entry.session.close()
            self._sessions.clear()

    async def _get(self, resource_id: str) -> DatabaseContainerSession:
        async with self._lock:
            resource = next((item for item in self._registry.resources if item.id == resource_id), None)
            if resource is None:
                raise LookupError("Database resource is unavailable")
            entry = self._sessions.get(resource_id)
            if entry is not None and entry.session.is_running:
                entry.last_used = monotonic()
                return entry.session
            if entry is not None:
                await entry.session.close()
            session = self._factory(resource)
            await session.start()
            self._sessions[resource_id] = _Managed(session=session, last_used=monotonic())
            return session
