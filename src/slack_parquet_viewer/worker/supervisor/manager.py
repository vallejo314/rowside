"""Keep Docker worker sessions behind a host-only supervisor boundary."""

import asyncio
import logging
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic, time
from typing import Protocol

from slack_parquet_viewer.domain.export import ExportFormat
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.query_session import (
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
from slack_parquet_viewer.domain.workbook import (
    WORKBOOK_IMPORT_TIMEOUT,
    WORKBOOK_PREVIEW_TIMEOUT,
    WorkbookCatalog,
    WorkbookDataset,
    WorkbookInspection,
    WorkbookPreview,
    WorkbookPreviewRequest,
    WorkbookSelection,
)
from slack_parquet_viewer.domain.worker_limits import WorkerLimits
from slack_parquet_viewer.worker.container.runner import ContainerWorkerSession
from slack_parquet_viewer.worker.container.runtime import DEFAULT_WORKER_IMAGE
from slack_parquet_viewer.worker.errors import SupervisorCapacityError as SupervisorCapacityError
from slack_parquet_viewer.worker.errors import UnknownSupervisorSession as UnknownSupervisorSession
from slack_parquet_viewer.worker.errors import WorkerTimeoutError

DEFAULT_MAX_SUPERVISED_WORKERS = 4
DEFAULT_WORKER_IDLE_SECONDS = 600
DEFAULT_ORPHAN_FILE_AGE_SECONDS = 3600
_SOURCE_KEY = re.compile(r"[0-9a-f]{32}")
_LOGGER = logging.getLogger(__name__)


class SupervisorWorker(Protocol):
    """Support the query operations exposed by the private supervisor."""

    @property
    def is_running(self) -> bool:
        """Report whether the worker is ready for another request."""

    async def start(self) -> "SupervisorWorker":
        """Start the worker before the supervisor publishes its session ID."""

    async def fetch_schema(self, *, dataset_id: str | None = None) -> ResultSchema:
        """Read the assigned source's columns."""

    async def workbook_catalog(self) -> WorkbookCatalog:
        """Discover worksheets and Tables."""

    async def workbook_preview(self, request: WorkbookPreviewRequest) -> WorkbookPreview:
        """Read one coordinate window."""

    async def workbook_import(self, request: WorkbookSelection) -> WorkbookDataset:
        """Create an immutable selected dataset."""

    async def workbook_inspect(self, request: WorkbookSelection) -> WorkbookInspection:
        """Inspect a selected range before confirmation."""

    async def run_query(self, request: QueryRowRequest) -> QueryRunResult:
        """Materialize one bounded SQL result."""

    async def fetch_query_rows(self, request: SnapshotRowRequest) -> RowBlock:
        """Page a materialized SQL result."""

    async def fetch_query_json(self, request: SnapshotRowRequest) -> SnapshotJsonPage:
        """Page formatted JSON from a materialized SQL result."""

    async def fetch_query_export(self, format: ExportFormat, request: SnapshotExportRequest) -> SnapshotExportResult:
        """Export a complete materialized SQL result in one format."""

    async def fetch_query_values(self, request: SnapshotValuesRequest) -> ValueOptionsResult:
        """Read picker values from a materialized result."""

    async def close(self) -> None:
        """Release the worker's container and connection."""


class WorkerSupervisor:
    """Assign one private source file to each reusable Docker worker."""

    def __init__(
        self,
        root: Path,
        *,
        image: str = DEFAULT_WORKER_IMAGE,
        max_workers: int = DEFAULT_MAX_SUPERVISED_WORKERS,
        idle_seconds: int = DEFAULT_WORKER_IDLE_SECONDS,
        limits: WorkerLimits | None = None,
        worker_factory: Callable[[Path, FileReader], SupervisorWorker] | None = None,
        clock: Callable[[], float] = monotonic,
        wall_clock: Callable[[], float] = time,
    ) -> None:
        """Keep worker capacity and idle time bounded for one supervisor."""
        if max_workers < 1 or idle_seconds < 1:
            raise ValueError("Supervisor worker and idle bounds must be positive")
        self._root = root.resolve()
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._max_workers = max_workers
        self._idle_seconds = idle_seconds
        self._clock = clock
        self._wall_clock = wall_clock
        self._limits = limits if limits is not None else WorkerLimits()
        self._worker_factory = worker_factory or (
            lambda path, reader: ContainerWorkerSession(path, image=image, reader=reader, limits=self._limits)
        )
        self._sessions: dict[str, _ManagedWorker] = {}
        self._source_sessions: dict[str, str] = {}
        self._open_lock = asyncio.Lock()

    async def open(self, source_key: str, reader: FileReader) -> str:
        """Start a worker only for a file inside the private source root.

        Raises:
            ValueError: If the source key or path is invalid.
            SupervisorCapacityError: If all worker slots are in use.
        """
        source = self._source_path(source_key)
        async with self._open_lock:
            await self._close_expired()
            existing = self._source_sessions.get(source_key)
            if existing is not None:
                if self._sessions[existing].reader != reader:
                    raise ValueError("Private source reader changed")
                return existing
            if len(self._sessions) >= self._max_workers:
                raise SupervisorCapacityError("Too many active row workers")
            worker = self._worker_factory(source, reader)
            await worker.start()
            session_id = secrets.token_urlsafe(24)
            while session_id in self._sessions:
                session_id = secrets.token_urlsafe(24)
            self._sessions[session_id] = _ManagedWorker(
                worker=worker, source=source, reader=reader, last_used=self._clock()
            )
            self._source_sessions[source_key] = session_id
            return session_id

    async def fetch_schema(self, session_id: str, *, dataset_id: str | None = None) -> ResultSchema:
        """Read schema from one running private worker."""
        entry = await self._get(session_id)
        async with entry.lock:
            self._require_running(entry)
            entry.last_used = self._clock()
            return (
                await entry.worker.fetch_schema()
                if dataset_id is None
                else await entry.worker.fetch_schema(dataset_id=dataset_id)
            )

    async def workbook_catalog(self, session_id: str) -> WorkbookCatalog:
        """Discover the assigned workbook under its session lock."""
        return await self._workbook_call(session_id, lambda worker: worker.workbook_catalog(), WORKBOOK_PREVIEW_TIMEOUT)

    async def workbook_preview(self, session_id: str, request: WorkbookPreviewRequest) -> WorkbookPreview:
        """Preview one worksheet window under its session lock."""
        return await self._workbook_call(
            session_id, lambda worker: worker.workbook_preview(request), WORKBOOK_PREVIEW_TIMEOUT
        )

    async def workbook_inspect(self, session_id: str, request: WorkbookSelection) -> WorkbookInspection:
        """Inspect types without allocating a dataset slot."""
        return await self._workbook_call(
            session_id, lambda worker: worker.workbook_inspect(request), WORKBOOK_IMPORT_TIMEOUT
        )

    async def workbook_import(self, session_id: str, request: WorkbookSelection) -> WorkbookDataset:
        """Create a dataset without setting a shared active selection."""
        return await self._workbook_call(
            session_id, lambda worker: worker.workbook_import(request), WORKBOOK_IMPORT_TIMEOUT
        )

    async def run_query(self, session_id: str, request: QueryRowRequest) -> QueryRunResult:
        """Run SQL inside the worker assigned to this session."""
        entry = await self._get(session_id)
        async with entry.lock:
            self._require_running(entry)
            entry.last_used = self._clock()
            return await entry.worker.run_query(request)

    async def fetch_query_rows(self, session_id: str, request: SnapshotRowRequest) -> RowBlock:
        """Page a stored result without rerunning its SQL."""
        entry = await self._get(session_id)
        async with entry.lock:
            self._require_running(entry)
            entry.last_used = self._clock()
            return await entry.worker.fetch_query_rows(request)

    async def fetch_query_json(self, session_id: str, request: SnapshotRowRequest) -> SnapshotJsonPage:
        """Page formatted JSON from a stored result."""
        entry = await self._get(session_id)
        async with entry.lock:
            self._require_running(entry)
            entry.last_used = self._clock()
            return await entry.worker.fetch_query_json(request)

    async def fetch_query_export(
        self, session_id: str, format: ExportFormat, request: SnapshotExportRequest
    ) -> SnapshotExportResult:
        """Export one stored result from its assigned worker."""
        entry = await self._get(session_id)
        async with entry.lock:
            self._require_running(entry)
            entry.last_used = self._clock()
            return await entry.worker.fetch_query_export(format, request)

    async def fetch_query_values(self, session_id: str, request: SnapshotValuesRequest) -> ValueOptionsResult:
        """Read choices from one stored result column."""
        entry = await self._get(session_id)
        async with entry.lock:
            self._require_running(entry)
            entry.last_used = self._clock()
            return await entry.worker.fetch_query_values(request)

    async def close(self, session_id: str) -> None:
        """Stop one worker and remove the private file it owned."""
        async with self._open_lock:
            entry = self._sessions.get(session_id)
            if entry is not None:
                await self._close_entry(entry)
                self._sessions.pop(session_id, None)
                self._source_sessions.pop(entry.source.parent.name, None)

    async def close_all(self) -> None:
        """Stop every worker when the supervisor process shuts down."""
        async with self._open_lock:
            for session_id, entry in list(self._sessions.items()):
                try:
                    await self._close_entry(entry)
                except Exception:
                    _LOGGER.exception("Could not close supervised worker %s", session_id)
                    continue
                self._sessions.pop(session_id, None)
                self._source_sessions.pop(entry.source.parent.name, None)

    async def reap_idle(self) -> None:
        """Stop idle workers even when no new source is opened."""
        async with self._open_lock:
            await self._close_expired()
            self._reap_orphan_files()

    async def _workbook_call[Result](
        self,
        session_id: str,
        operation: Callable[[SupervisorWorker], Awaitable[Result]],
        timeout_seconds: float,
    ) -> Result:
        """Include shared-worker queue time in workbook operation deadlines."""
        try:
            async with asyncio.timeout(timeout_seconds):
                entry = await self._get(session_id)
                async with entry.lock:
                    self._require_running(entry)
                    entry.last_used = self._clock()
                    return await operation(entry.worker)
        except TimeoutError as error:
            raise WorkerTimeoutError("Workbook operation exceeded its deadline") from error

    async def _get(self, session_id: str) -> "_ManagedWorker":
        entry = self._sessions.get(session_id)
        if entry is None:
            raise UnknownSupervisorSession("Unknown or expired row worker")
        if self._clock() - entry.last_used >= self._idle_seconds or not entry.worker.is_running:
            await self.close(session_id)
            raise UnknownSupervisorSession("Unknown or expired row worker")
        entry.last_used = self._clock()
        return entry

    def _source_path(self, source_key: str) -> Path:
        """Reject traversal and symlinked files before Docker sees a mount."""
        if _SOURCE_KEY.fullmatch(source_key) is None:
            raise ValueError("Invalid private source key")
        directory = self._root / source_key
        source = directory / "source"
        if directory.is_symlink() or source.is_symlink():
            raise ValueError("Private source cannot be a symlink")
        resolved = source.resolve(strict=True)
        if resolved.parent != directory or not resolved.is_file():
            raise ValueError("Private source is outside the configured root")
        return resolved

    async def _close_expired(self) -> None:
        """Free idle slots before admitting another worker."""
        now = self._clock()
        expired = [
            key
            for key, entry in self._sessions.items()
            if now - entry.last_used >= self._idle_seconds or not entry.worker.is_running
        ]
        for key in expired:
            entry = self._sessions[key]
            try:
                await self._close_entry(entry)
            except Exception:
                _LOGGER.exception("Could not reap supervised worker %s", key)
                continue
            self._sessions.pop(key, None)
            self._source_sessions.pop(entry.source.parent.name, None)

    def _reap_orphan_files(self) -> None:
        """Remove old private copies with no worker in this supervisor."""
        cutoff = self._wall_clock() - DEFAULT_ORPHAN_FILE_AGE_SECONDS
        for directory in self._root.iterdir():
            if _SOURCE_KEY.fullmatch(directory.name) is None or directory.is_symlink() or not directory.is_dir():
                continue
            if directory.name in self._source_sessions:
                continue
            try:
                children = list(directory.iterdir())
                if any(
                    child.is_symlink()
                    or not child.is_file()
                    or (child.name not in ("source", "source.parquet") and not child.name.startswith(".slack-file-"))
                    for child in children
                ):
                    continue
                newest_write = max((directory.stat().st_mtime, *(child.stat().st_mtime for child in children)))
                if newest_write > cutoff:
                    continue
                for child in children:
                    child.unlink()
                directory.rmdir()
            except OSError:
                _LOGGER.exception("Could not remove an orphaned private source")

    async def _close_entry(self, entry: "_ManagedWorker") -> None:
        async with entry.lock:
            entry.closed = True
            try:
                await entry.worker.close()
            except BaseException:
                entry.closed = False
                raise
            entry.source.unlink(missing_ok=True)
            entry.source.parent.rmdir()

    def _require_running(self, entry: "_ManagedWorker") -> None:
        """Reject a close that won the race for this worker."""
        if entry.closed or not entry.worker.is_running:
            raise UnknownSupervisorSession("Unknown or expired row worker")


@dataclass
class _ManagedWorker:
    worker: SupervisorWorker
    source: Path
    reader: FileReader
    last_used: float
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    closed: bool = False
