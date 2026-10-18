"""Bind a viewer's Slack file to one private supervisor worker."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from typing import Protocol

from slack_parquet_viewer.domain.export import ExportFormat
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.query_session import (
    QueryApplyRequest,
    QueryApplyResult,
    QueryRunResult,
    SnapshotExportRequest,
    SnapshotExportResult,
    SnapshotJsonPage,
    SnapshotRowRequest,
    SnapshotValuesRequest,
)
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.schema import ResultSchema
from slack_parquet_viewer.domain.source_reader import FileReader
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.domain.workbook import (
    WorkbookCatalog,
    WorkbookDataset,
    WorkbookInspection,
    WorkbookPreview,
    WorkbookPreviewRequest,
    WorkbookSelection,
)
from slack_parquet_viewer.hosted.file_source import PreparedSlackFile, SlackFilePreparer
from slack_parquet_viewer.hosted.models import ViewerSourceInfo
from slack_parquet_viewer.worker.errors import SupervisorOpenRejected, UnknownSupervisorSession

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


class HostedQueryManager:
    """Reuse one isolated worker per Slack user and file scope."""

    def __init__(
        self,
        preparer: SlackFilePreparer,
        supervisor: PrivateWorkerClient,
        *,
        max_workers: int = DEFAULT_MAX_VIEWER_WORKERS,
        idle_seconds: int = DEFAULT_VIEWER_WORKER_IDLE_SECONDS,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        """Configure viewer capacity and idle expiry for one API process."""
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

    async def source_info(self, scope: ViewerScope) -> ViewerSourceInfo:
        """Return checked source metadata without exposing its private path."""
        return (await self._get(scope)).file.metadata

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
        """Stop all workers and close the private supervisor connection."""
        async with self._lock:
            self._closed = True
            pending = list(self._pending.values())
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        async with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            try:
                await self._release(session)
            except Exception:
                _LOGGER.exception("Could not close a viewer worker")
        await self._supervisor.aclose()

    async def _get(self, scope: ViewerScope) -> "_ScopedWorker":
        """Reuse this scope's worker or prepare and assign a private file."""
        async with self._lock:
            if self._closed:
                raise RuntimeError("Viewer workers are shutting down")
            now = self._clock()
            existing = self._sessions.get(scope)
            if existing is not None and now - existing.last_used < self._idle_seconds:
                existing.last_used = now
                return existing
            pending = self._pending.get(scope)
            if pending is None:
                expired: _ScopedWorker | None = None
                if existing is not None:
                    expired = self._sessions.pop(scope)
                elif len(self._sessions) + len(self._pending) >= self._max_workers:
                    expired_scope = next(
                        (key for key, entry in self._sessions.items() if now - entry.last_used >= self._idle_seconds),
                        None,
                    )
                    if expired_scope is not None:
                        expired = self._sessions.pop(expired_scope)
                if len(self._sessions) + len(self._pending) >= self._max_workers:
                    if expired is not None:
                        self._sessions[expired.file.scope] = expired
                    raise HostedWorkerCapacityError("Too many active viewer workers")
                pending = asyncio.create_task(self._prepare_and_publish(scope, expired))
                pending.add_done_callback(lambda finished: None if finished.cancelled() else finished.exception())
                self._pending[scope] = pending
        return await asyncio.shield(pending)

    async def _prepare_and_publish(self, scope: ViewerScope, expired: "_ScopedWorker | None") -> "_ScopedWorker":
        """Finish one admission even if its first HTTP waiter disconnects."""
        released = False
        try:
            if expired is not None:
                await self._release(expired)
                released = True
            file = await self._preparer.prepare(scope)
            try:
                session_id = await self._supervisor.open(file.source_key, file.reader)
            except SupervisorOpenRejected:
                file.remove()
                raise
            # A lost open response may hide a live worker; the supervisor reaps its file later.
            session = _ScopedWorker(file=file, session_id=session_id, last_used=self._clock())
        except BaseException:
            if expired is not None and not released:
                self._sessions[expired.file.scope] = expired
            self._pending.pop(scope, None)
            raise
        self._pending.pop(scope, None)
        self._sessions[scope] = session
        return session

    async def _call[Result](self, scope: ViewerScope, operation: Callable[[str], Awaitable[Result]]) -> Result:
        """Forget a dead supervisor session so the next request can prepare again."""
        session = await self._get(scope)
        try:
            return await operation(session.session_id)
        except UnknownSupervisorSession:
            if self._sessions.get(scope) is session:
                self._sessions.pop(scope)
            try:
                await self._release(session)
            except Exception:
                _LOGGER.exception("Could not release an expired viewer worker")
            raise

    async def _release(self, session: "_ScopedWorker") -> None:
        """Close a worker, including its file after a supervisor restart."""
        await self._supervisor.close(session.session_id)
        try:
            session.file.remove()
        except OSError:
            _LOGGER.exception("Could not remove a released private source")


@dataclass
class _ScopedWorker:
    file: PreparedSlackFile
    session_id: str
    last_used: float
