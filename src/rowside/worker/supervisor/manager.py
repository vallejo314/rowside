"""Host-side Docker file-worker supervisor, worker protocol, and pool defaults.

Defines `WorkerSupervisor`, `SupervisorWorker`, `DEFAULT_MAX_SUPERVISED_WORKERS`
(4), `DEFAULT_WORKER_IDLE_SECONDS` (600), and `DEFAULT_ORPHAN_FILE_AGE_SECONDS`
(3600). Binds staged private source files inside one `0o700` root to isolated
Docker workers and cleans up expired workers and orphaned files.
"""

import asyncio
import logging
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic, time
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
from rowside.domain.workbook import (
    WORKBOOK_IMPORT_TIMEOUT,
    WORKBOOK_PREVIEW_TIMEOUT,
    WorkbookCatalog,
    WorkbookDataset,
    WorkbookInspection,
    WorkbookPreview,
    WorkbookPreviewRequest,
    WorkbookSelection,
)
from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.container.runner import ContainerWorkerSession
from rowside.worker.container.runtime import DEFAULT_WORKER_IMAGE
from rowside.worker.errors import SupervisorCapacityError as SupervisorCapacityError
from rowside.worker.errors import UnknownSupervisorSessionError as UnknownSupervisorSessionError
from rowside.worker.errors import WorkerProcessError, WorkerTimeoutError
from rowside.worker.session import DEFAULT_TIMEOUT_SECONDS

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

    async def apply_query(self, request: QueryApplyRequest) -> QueryApplyResult:
        """Import and query a selection in one worker command."""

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


@dataclass
class _ManagedWorker:
    """Track worker cleanup separately from ownership of its staged source file."""

    worker: SupervisorWorker
    source_key: str
    source: Path
    reader: FileReader
    last_used: float
    owns_source: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    closed: bool = False

    @property
    def is_available(self) -> bool:
        """Report whether this entry can accept query operations."""
        return self.owns_source and not self.closed and self.worker.is_running


class WorkerSupervisor:
    """Own and supervise reusable file workers under one private source root.

    Creates `root` with mode `0o700` on initialization and rejects non-positive
    `max_workers` or `idle_seconds` (`ValueError`). Serializes `open`, `close`,
    `close_all`, and `reap_idle` behind a supervisor-wide lifecycle lock, and
    serializes commands for each session behind a per-session lock (counting
    lock wait time toward each operation's deadline).

    Every session command raises `UnknownSupervisorSessionError` if the session
    is unknown, closed, or expired (closing an expired entry first), and
    `WorkerTimeoutError` if the operation exceeds its deadline.
    """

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
        """Create a file-worker supervisor bounded by `max_workers` and `idle_seconds`."""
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
        """Start or reuse a worker for a validated 32-hex `source_key` under `root`.

        Validates that `source_key` is a 32-character lowercase hex directory
        containing a non-symlink `source` file inside `root`. Reaps expired
        workers first; if `source_key` already has an available session with
        the same `reader`, returns that `session_id`.

        If `worker.start()` fails or is cancelled, closes the worker under
        `complete_cleanup` without deleting the staged source file (ownership
        transfers only after `start()` succeeds) and drops the entry only if
        cleanup succeeds.

        Raises:
            FileNotFoundError: If `root / source_key / "source"` does not exist.
            ValueError: If `source_key` is malformed, uses symlinks, points to
                a non-regular file, escapes `root`, or reuses an active source
                with a different `reader`.
            SupervisorCapacityError: If `max_workers` slots remain occupied
                after reaping expired workers.
            WorkerTimeoutError: If worker startup exceeds its deadline.
            WorkerProcessError: If an earlier failed worker for `source_key`
                still awaits cleanup, or if worker startup fails.
        """
        source = self._source_path(source_key)
        async with self._open_lock:
            await self._close_expired()
            existing = self._source_sessions.get(source_key)
            if existing is not None:
                entry = self._sessions[existing]
                if not entry.is_available:
                    raise WorkerProcessError("Previous worker cleanup is still pending")
                if entry.reader != reader:
                    raise ValueError("Private source reader changed")
                return existing
            if len(self._sessions) >= self._max_workers:
                raise SupervisorCapacityError("Too many active row workers")
            worker = self._worker_factory(source, reader)
            session_id = secrets.token_urlsafe(24)
            while session_id in self._sessions:
                session_id = secrets.token_urlsafe(24)
            entry = _ManagedWorker(
                worker=worker, source_key=source_key, source=source, reader=reader, last_used=self._clock()
            )
            self._sessions[session_id] = entry
            self._source_sessions[source_key] = session_id
            try:
                await worker.start()
            except BaseException:
                cleanup = asyncio.create_task(self._close_entry(entry))
                try:
                    await complete_cleanup(cleanup)
                except Exception:
                    _LOGGER.exception("Could not clean up failed file worker %s", session_id)
                finally:
                    if cleanup.done() and not cleanup.cancelled() and cleanup.exception() is None:
                        self._forget_entry(session_id, entry)
                raise
            entry.owns_source = True
            entry.last_used = self._clock()
            return session_id

    async def fetch_schema(self, session_id: str, *, dataset_id: str | None = None) -> ResultSchema:
        """Read schema from one running private worker."""
        return await self._call(
            session_id,
            lambda worker: worker.fetch_schema() if dataset_id is None else worker.fetch_schema(dataset_id=dataset_id),
        )

    async def workbook_catalog(self, session_id: str) -> WorkbookCatalog:
        """Discover the assigned workbook under its session lock."""
        return await self._call(session_id, lambda worker: worker.workbook_catalog(), WORKBOOK_PREVIEW_TIMEOUT)

    async def workbook_preview(self, session_id: str, request: WorkbookPreviewRequest) -> WorkbookPreview:
        """Preview one worksheet window under its session lock."""
        return await self._call(session_id, lambda worker: worker.workbook_preview(request), WORKBOOK_PREVIEW_TIMEOUT)

    async def workbook_inspect(self, session_id: str, request: WorkbookSelection) -> WorkbookInspection:
        """Inspect types without allocating a dataset slot."""
        return await self._call(session_id, lambda worker: worker.workbook_inspect(request), WORKBOOK_IMPORT_TIMEOUT)

    async def workbook_import(self, session_id: str, request: WorkbookSelection) -> WorkbookDataset:
        """Create a dataset without setting a shared active selection."""
        return await self._call(session_id, lambda worker: worker.workbook_import(request), WORKBOOK_IMPORT_TIMEOUT)

    async def apply_query(self, session_id: str, request: QueryApplyRequest) -> QueryApplyResult:
        """Apply a durable query in the assigned worker.

        Extends the supervisor deadline by `WORKBOOK_IMPORT_TIMEOUT` when
        `request.workbook` is set, matching `WorkerSession` and
        `SupervisorHttpClient`.
        """
        timeout_seconds = DEFAULT_TIMEOUT_SECONDS + (WORKBOOK_IMPORT_TIMEOUT if request.workbook else 0)
        return await self._call(session_id, lambda worker: worker.apply_query(request), timeout_seconds)

    async def run_query(self, session_id: str, request: QueryRowRequest) -> QueryRunResult:
        """Run SQL inside the worker assigned to this session."""
        return await self._call(session_id, lambda worker: worker.run_query(request))

    async def fetch_query_rows(self, session_id: str, request: SnapshotRowRequest) -> RowBlock:
        """Page a stored result without rerunning its SQL."""
        return await self._call(session_id, lambda worker: worker.fetch_query_rows(request))

    async def fetch_query_json(self, session_id: str, request: SnapshotRowRequest) -> SnapshotJsonPage:
        """Page formatted JSON from a stored result."""
        return await self._call(session_id, lambda worker: worker.fetch_query_json(request))

    async def fetch_query_export(
        self, session_id: str, format: ExportFormat, request: SnapshotExportRequest
    ) -> SnapshotExportResult:
        """Export one stored result from its assigned worker."""
        return await self._call(
            session_id, lambda worker: worker.fetch_query_export(format, request), self._limits.export_timeout_seconds
        )

    async def fetch_query_values(self, session_id: str, request: SnapshotValuesRequest) -> ValueOptionsResult:
        """Read choices from one stored result column."""
        return await self._call(session_id, lambda worker: worker.fetch_query_values(request))

    async def close(self, session_id: str) -> None:
        """Stop one worker under `complete_cleanup` and remove its owned source file.

        No-op if `session_id` is unknown. Deletes `source` and its parent
        directory only if startup completed and transferred ownership. If
        closing fails, propagates the error and keeps the entry tracked.
        """
        await complete_cleanup(asyncio.create_task(self._close_owned(session_id)))

    async def close_all(self) -> None:
        """Stop every supervised worker under `complete_cleanup`.

        Logs and continues if an individual worker fails to close (leaving
        failed entries tracked rather than dropping them).
        """
        await complete_cleanup(asyncio.create_task(self._close_all()))

    async def reap_idle(self) -> None:
        """Close expired or unavailable workers and delete stale orphaned source directories.

        Skips busy sessions whose per-session lock is held. Removes untracked
        32-hex directories under `root` older than
        `DEFAULT_ORPHAN_FILE_AGE_SECONDS` (1 hour) when every child is a
        regular, non-symlink `source`, `source.parquet`, or `.slack-file-*`
        file.
        """
        async with self._open_lock:
            await self._close_expired()
            self._reap_orphan_files()

    async def _close_all(self) -> None:
        async with self._open_lock:
            for session_id, entry in list(self._sessions.items()):
                try:
                    await self._close_entry(entry)
                except Exception:
                    _LOGGER.exception("Could not close supervised worker %s", session_id)
                    continue
                self._forget_entry(session_id, entry)

    async def _close_owned(self, session_id: str) -> None:
        async with self._open_lock:
            entry = self._sessions.get(session_id)
            if entry is not None:
                await self._close_entry(entry)
                self._forget_entry(session_id, entry)

    async def _call[Result](
        self,
        session_id: str,
        operation: Callable[[SupervisorWorker], Awaitable[Result]],
        timeout_seconds: float | None = None,
    ) -> Result:
        """Include shared-worker queue time in each operation's deadline."""
        try:
            async with asyncio.timeout(DEFAULT_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds):
                entry = await self._get(session_id)
                async with entry.lock:
                    self._require_running(entry)
                    entry.last_used = self._clock()
                    try:
                        return await operation(entry.worker)
                    finally:
                        entry.last_used = self._clock()
        except WorkerTimeoutError:
            raise
        except TimeoutError as error:
            raise WorkerTimeoutError("Row worker operation exceeded its deadline") from error

    async def _get(self, session_id: str) -> _ManagedWorker:
        entry = self._sessions.get(session_id)
        if entry is None:
            raise UnknownSupervisorSessionError("Unknown or expired row worker")
        if self._is_expired(entry, self._clock()):
            await self.close(session_id)
            raise UnknownSupervisorSessionError("Unknown or expired row worker")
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
        expired = [key for key, entry in self._sessions.items() if self._is_expired(entry, now)]
        for key in expired:
            entry = self._sessions[key]
            try:
                await self._close_entry(entry)
            except Exception:
                _LOGGER.exception("Could not reap supervised worker %s", key)
                continue
            self._forget_entry(key, entry)

    def _is_expired(self, entry: _ManagedWorker, now: float) -> bool:
        return not entry.is_available or (not entry.lock.locked() and now - entry.last_used >= self._idle_seconds)

    def _forget_entry(self, session_id: str, entry: _ManagedWorker) -> None:
        self._sessions.pop(session_id, None)
        self._source_sessions.pop(entry.source_key, None)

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

    async def _close_entry(self, entry: _ManagedWorker) -> None:
        async with entry.lock:
            entry.closed = True
            await entry.worker.close()
            if entry.owns_source:
                entry.source.unlink(missing_ok=True)
                try:
                    entry.source.parent.rmdir()
                except FileNotFoundError:
                    pass

    def _require_running(self, entry: _ManagedWorker) -> None:
        """Reject a close that won the race for this worker."""
        if not entry.is_available:
            raise UnknownSupervisorSessionError("Unknown or expired row worker")
