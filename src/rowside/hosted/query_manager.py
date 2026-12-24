"""Viewer-scoped file worker pool (`HostedQueryManager`) and supervisor client protocol (`PrivateWorkerClient`).

Reuses one isolated supervisor worker per `(team_id, user_id, file_id)` scope
within `DEFAULT_MAX_VIEWER_WORKERS` / `DEFAULT_VIEWER_WORKER_IDLE_SECONDS`,
raising `HostedWorkerCapacityError` when active workers hit the cap and
cleaning up private file copies when workers stop.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import Protocol

from rowside.async_cleanup import complete_cleanup
from rowside.domain.export import ExportFormat
from rowside.domain.query_request import QueryRowRequest
from rowside.domain.query_session import (
    QueryApplyRequest,
    QueryApplyResult,
    QueryRunResult,
    SnapshotExportRequest,
    SnapshotExportResult,
    SnapshotJsonPage,
    SnapshotRowRequest,
    SnapshotValuesRequest,
)
from rowside.domain.row_block import RowBlock
from rowside.domain.schema import ResultSchema
from rowside.domain.source_reader import FileReader
from rowside.domain.string_filter import ValueOptionsResult
from rowside.domain.viewer_scope import ViewerScope
from rowside.domain.workbook import (
    WorkbookCatalog,
    WorkbookDataset,
    WorkbookInspection,
    WorkbookPreview,
    WorkbookPreviewRequest,
    WorkbookSelection,
)
from rowside.hosted.file_source import PreparedSlackFile, SlackFilePreparer
from rowside.hosted.models import ViewerSourceInfo
from rowside.worker.errors import SupervisorOpenRejectedError, UnknownSupervisorSessionError, WorkerProcessError

DEFAULT_MAX_VIEWER_WORKERS = 4
DEFAULT_VIEWER_WORKER_IDLE_SECONDS = 600
_LOGGER = logging.getLogger(__name__)


class PrivateWorkerClient(Protocol):
    """Expose only the private supervisor operations the API needs."""

    async def open(self, source_key: str, reader: FileReader) -> str:
        """Create a worker for a host-owned source copy."""

    async def fetch_schema(self, session_id: str, *, dataset_id: str | None = None) -> ResultSchema:
        """Read the assigned file schema."""

    async def workbook_catalog(self, session_id: str) -> WorkbookCatalog:
        """Discover worksheets and Tables."""

    async def workbook_preview(self, session_id: str, request: WorkbookPreviewRequest) -> WorkbookPreview:
        """Read one coordinate window."""

    async def workbook_import(self, session_id: str, request: WorkbookSelection) -> WorkbookDataset:
        """Create an immutable selected dataset."""

    async def workbook_inspect(self, session_id: str, request: WorkbookSelection) -> WorkbookInspection:
        """Inspect a selected range before confirmation."""

    async def apply_query(self, session_id: str, request: QueryApplyRequest) -> QueryApplyResult:
        """Apply a selection and SQL as one worker operation."""

    async def run_query(self, session_id: str, request: QueryRowRequest) -> QueryRunResult:
        """Materialize one SQL result."""

    async def fetch_query_rows(self, session_id: str, request: SnapshotRowRequest) -> RowBlock:
        """Page a stored SQL result."""

    async def fetch_query_json(self, session_id: str, request: SnapshotRowRequest) -> SnapshotJsonPage:
        """Page formatted JSON from a stored SQL result."""

    async def fetch_query_export(
        self, session_id: str, format: ExportFormat, request: SnapshotExportRequest
    ) -> SnapshotExportResult:
        """Export a complete stored SQL result in the selected format."""

    async def fetch_query_values(self, session_id: str, request: SnapshotValuesRequest) -> ValueOptionsResult:
        """Read picker values from a stored SQL result."""

    async def close(self, session_id: str) -> None:
        """Stop one worker and remove its private file."""

    async def aclose(self) -> None:
        """Close the internal supervisor connection."""


class HostedWorkerCapacityError(RuntimeError):
    """Report that a new viewer would exceed the API's worker cap."""


@dataclass
class _ScopedWorker:
    file: PreparedSlackFile
    session_id: str
    last_used: float
    active_count: int = 0
    idle: asyncio.Event = field(default_factory=asyncio.Event)
    close_task: asyncio.Task[None] | None = None

    def __post_init__(self) -> None:
        """Mark the worker idle until its first operation."""
        self.idle.set()


class HostedQueryManager:
    """Pool and lifecycle owner for per-viewer file workers.

    Maps each `ViewerScope` to at most one isolated worker, capped at
    `max_workers` (default 4) with `idle_seconds` (default 600s) idle expiry.

    - Concurrent requests for the same `scope` share one in-flight admission
      task (shielded so one client disconnect doesn't abort admission for other
      waiters).
    - Idle expiry is checked lazily during acquisition (no background timer): a
      returning `scope` past `idle_seconds` evicts its old worker and re-runs
      Slack access checks, and an acquisition at `max_workers` evicts an idle
      expired or closing worker before raising `HostedWorkerCapacityError`.
    - If a supervisor call raises `UnknownSupervisorSessionError`, awaits
      `complete_cleanup` on the release task before re-raising (removing the
      entry on success or leaving it attached for retry if cleanup fails).
    - Once `close_all` starts, new requests fail with `WorkerProcessError`.
    """

    def __init__(
        self,
        preparer: SlackFilePreparer,
        supervisor: PrivateWorkerClient,
        *,
        max_workers: int = DEFAULT_MAX_VIEWER_WORKERS,
        idle_seconds: int = DEFAULT_VIEWER_WORKER_IDLE_SECONDS,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        """Create a worker pool with positive `max_workers` and `idle_seconds` bounds.

        Raises `ValueError` if either bound is less than 1.
        """
        if max_workers < 1 or idle_seconds < 1:
            raise ValueError("Viewer worker and idle bounds must be positive")
        self._preparer = preparer
        self._supervisor = supervisor
        self._max_workers = max_workers
        self._idle_seconds = idle_seconds
        self._clock = clock
        self._sessions: dict[ViewerScope, _ScopedWorker] = {}
        self._pending: dict[ViewerScope, asyncio.Task[_ScopedWorker]] = {}
        self._lock = asyncio.Lock()
        self._closed = False
        self._close_task: asyncio.Task[None] | None = None

    async def source_info(self, scope: ViewerScope) -> ViewerSourceInfo:
        """Return checked source metadata without exposing its private path."""
        session = await self._acquire(scope)
        try:
            return session.file.metadata
        finally:
            self._finish_operation(session)

    async def fetch_schema(self, scope: ViewerScope, *, dataset_id: str | None = None) -> ResultSchema:
        """Read columns from this viewer's assigned file."""
        if dataset_id is None:
            return await self._call(scope, self._supervisor.fetch_schema)
        return await self._call(
            scope, lambda session_id: self._supervisor.fetch_schema(session_id, dataset_id=dataset_id)
        )

    async def workbook_catalog(self, scope: ViewerScope) -> WorkbookCatalog:
        """Discover workbook choices in the authorized source worker."""
        return await self._call(scope, self._supervisor.workbook_catalog)

    async def workbook_preview(self, scope: ViewerScope, request: WorkbookPreviewRequest) -> WorkbookPreview:
        """Read a coordinate preview in the authorized source worker."""
        return await self._call(scope, lambda session_id: self._supervisor.workbook_preview(session_id, request))

    async def workbook_import(self, scope: ViewerScope, request: WorkbookSelection) -> WorkbookDataset:
        """Create a dataset while retaining the shared source worker."""
        return await self._call(scope, lambda session_id: self._supervisor.workbook_import(session_id, request))

    async def workbook_inspect(self, scope: ViewerScope, request: WorkbookSelection) -> WorkbookInspection:
        """Inspect selected types without committing viewer state."""
        return await self._call(scope, lambda session_id: self._supervisor.workbook_inspect(session_id, request))

    async def apply_query(self, scope: ViewerScope, request: QueryApplyRequest) -> QueryApplyResult:
        """Apply durable query state in the authorized worker."""
        return await self._call(scope, lambda session_id: self._supervisor.apply_query(session_id, request))

    async def run_query(self, scope: ViewerScope, request: QueryRowRequest) -> QueryRunResult:
        """Run SQL only in the worker assigned to this scope."""
        return await self._call(scope, lambda session_id: self._supervisor.run_query(session_id, request))

    async def fetch_query_rows(self, scope: ViewerScope, request: SnapshotRowRequest) -> RowBlock:
        """Page a result in the worker assigned to this scope."""
        return await self._call(scope, lambda session_id: self._supervisor.fetch_query_rows(session_id, request))

    async def fetch_query_json(self, scope: ViewerScope, request: SnapshotRowRequest) -> SnapshotJsonPage:
        """Page formatted JSON in the worker assigned to this scope."""
        return await self._call(scope, lambda session_id: self._supervisor.fetch_query_json(session_id, request))

    async def fetch_query_export(
        self, scope: ViewerScope, format: ExportFormat, request: SnapshotExportRequest
    ) -> SnapshotExportResult:
        """Export the scoped worker's stored result in the selected format."""
        return await self._call(
            scope, lambda session_id: self._supervisor.fetch_query_export(session_id, format, request)
        )

    async def fetch_query_values(self, scope: ViewerScope, request: SnapshotValuesRequest) -> ValueOptionsResult:
        """Read choices in the worker assigned to this scope."""
        return await self._call(scope, lambda session_id: self._supervisor.fetch_query_values(session_id, request))

    async def close_all(self) -> None:
        """Drain admissions and active requests, stop all workers, and close the supervisor pool.

        Marks the manager permanently closed first, waits for in-flight
        admissions and active operations to finish, stops every worker and
        removes its private file, then closes the supervisor HTTP pool.
        Concurrent callers share one attempt shielded by `complete_cleanup`.
        If any worker cleanup fails, raises that error (or a
        `BaseExceptionGroup` for multiple failures) without calling
        `supervisor.aclose()` so retrying `close_all` can still reach the
        supervisor.
        """
        self._closed = True
        if self._close_task is None or (
            self._close_task.done() and (self._close_task.cancelled() or self._close_task.exception() is not None)
        ):
            self._close_task = asyncio.create_task(self._close_all())
        await complete_cleanup(self._close_task)

    async def _close_all(self) -> None:
        async with self._lock:
            pending = list(self._pending.values())
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        async with self._lock:
            cleanups = [self._start_release(session) for session in self._sessions.values()]
        results = await asyncio.gather(*cleanups, return_exceptions=True)
        errors = [
            result for result in results if isinstance(result, (Exception, asyncio.CancelledError, BaseExceptionGroup))
        ]
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("Could not close viewer workers", errors)
        await self._supervisor.aclose()

    async def _acquire(self, scope: ViewerScope) -> _ScopedWorker:
        """Reserve an active use, waiting for admission or obsolete-worker cleanup."""
        while True:
            async with self._lock:
                if self._closed:
                    raise WorkerProcessError("Viewer workers are shutting down")
                now = self._clock()
                existing = self._sessions.get(scope)
                if (
                    existing is not None
                    and existing.close_task is None
                    and (existing.active_count > 0 or now - existing.last_used < self._idle_seconds)
                ):
                    existing.active_count += 1
                    existing.idle.clear()
                    return existing
                pending = self._pending.get(scope)
                if existing is not None:
                    cleanup = self._start_release(existing)
                elif pending is not None:
                    cleanup = None
                elif len(self._sessions) + len(self._pending) >= self._max_workers:
                    expired = next(
                        (
                            entry
                            for entry in self._sessions.values()
                            if entry.active_count == 0
                            and (entry.close_task is not None or now - entry.last_used >= self._idle_seconds)
                        ),
                        None,
                    )
                    if expired is None:
                        raise HostedWorkerCapacityError("Too many active viewer workers")
                    cleanup = self._start_release(expired)
                else:
                    cleanup = None
                    pending = asyncio.create_task(self._prepare_and_publish(scope))
                    pending.add_done_callback(lambda finished: None if finished.cancelled() else finished.exception())
                    self._pending[scope] = pending
            if cleanup is not None:
                await asyncio.shield(cleanup)
            elif pending is not None:
                await asyncio.shield(pending)

    async def _prepare_and_publish(self, scope: ViewerScope) -> _ScopedWorker:
        """Finish one admission even if its first HTTP waiter disconnects."""
        try:
            file = await self._preparer.prepare(scope)
            try:
                session_id = await self._supervisor.open(file.source_key, file.reader)
            except SupervisorOpenRejectedError:
                file.discard_after_failure()
                raise
            # A lost open response may hide a live worker; the supervisor reaps its file later.
            session = _ScopedWorker(file=file, session_id=session_id, last_used=self._clock())
        except BaseException:
            self._pending.pop(scope, None)
            raise
        self._pending.pop(scope, None)
        self._sessions[scope] = session
        return session

    async def _call[Result](self, scope: ViewerScope, operation: Callable[[str], Awaitable[Result]]) -> Result:
        """Forget a dead supervisor session so the next request can prepare again."""
        session = await self._acquire(scope)
        cleanup: asyncio.Task[None] | None = None
        try:
            return await operation(session.session_id)
        except UnknownSupervisorSessionError:
            cleanup = self._start_release(session)
            raise
        finally:
            self._finish_operation(session)
            if cleanup is not None:
                try:
                    await complete_cleanup(cleanup)
                except Exception:
                    _LOGGER.exception("Could not release an expired viewer worker")

    def _finish_operation(self, session: _ScopedWorker) -> None:
        session.active_count -= 1
        session.last_used = self._clock()
        if session.active_count == 0:
            session.idle.set()

    def _start_release(self, session: _ScopedWorker) -> asyncio.Task[None]:
        """Keep one retryable cleanup task attached to its owned session."""
        if session.close_task is None or (
            session.close_task.done() and (session.close_task.cancelled() or session.close_task.exception() is not None)
        ):
            session.close_task = asyncio.create_task(self._release(session))
            session.close_task.add_done_callback(
                lambda finished: None if finished.cancelled() else finished.exception()
            )
        return session.close_task

    async def _release(self, session: _ScopedWorker) -> None:
        """Close a worker, including its file after a supervisor restart."""
        await session.idle.wait()
        await self._supervisor.close(session.session_id)
        session.file.remove()
        async with self._lock:
            if self._sessions.get(session.file.scope) is session:
                self._sessions.pop(session.file.scope)
