"""Lazy Docker container worker manager (`DemoSessionManager`) for the local demo web API.

Maintains one reusable `ContainerWorkerSession` for a startup-selected local
file and restarts it on the next request if the container stops.
"""

import asyncio
import os
from pathlib import Path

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
from rowside.domain.source_reader import file_reader_from_filename
from rowside.domain.string_filter import ValueOptionsResult
from rowside.domain.workbook import (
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
from rowside.worker.errors import WorkerProcessError, WorkerTimeoutError


class DemoSessionManager:
    """Reusable single-container worker controller for one local demo source file.

    Runs on the Docker host with local Docker access (unlike the hosted API,
    which uses a separate worker supervisor and credential boundary). Uses
    `ROWSIDE_DEMO_WORKER_IMAGE` (or `DEFAULT_WORKER_IMAGE`) when `image` is
    omitted, serializes container startup and restart under an `asyncio.Lock`,
    and wraps `ContainerWorkerSession.start()` `OSError` into `WorkerProcessError`. Call `close()` on
    application shutdown to stop the container.
    """

    def __init__(self, path: Path, *, image: str | None = None, limits: WorkerLimits | None = None) -> None:
        """Record the fixed source `path`, Docker `image`, and `limits` without starting the container yet."""
        self._path = path
        self._image = image if image is not None else os.environ.get("ROWSIDE_DEMO_WORKER_IMAGE", DEFAULT_WORKER_IMAGE)
        self._limits = limits if limits is not None else WorkerLimits()
        self._start_lock = asyncio.Lock()
        self._session: ContainerWorkerSession | None = None

    async def fetch_schema(self, *, dataset_id: str | None = None) -> ResultSchema:
        """Read the selected source's columns from the reusable worker."""
        session = await self._get_session()
        if dataset_id is None:
            return await session.fetch_schema()
        return await session.fetch_schema(dataset_id=dataset_id)

    async def workbook_catalog(self) -> WorkbookCatalog:
        """Discover the selected local workbook."""
        session = await self._get_session()
        return await session.workbook_catalog()

    async def workbook_preview(self, request: WorkbookPreviewRequest) -> WorkbookPreview:
        """Preview a bounded source window."""
        session = await self._get_session()
        return await session.workbook_preview(request)

    async def workbook_import(self, request: WorkbookSelection) -> WorkbookDataset:
        """Import an immutable workbook selection."""
        session = await self._get_session()
        return await session.workbook_import(request)

    async def workbook_inspect(self, request: WorkbookSelection) -> WorkbookInspection:
        """Inspect a candidate without allocating a dataset slot."""
        session = await self._get_session()
        return await session.workbook_inspect(request)

    async def apply_query(self, request: QueryApplyRequest) -> QueryApplyResult:
        """Apply a selection and query in one serialized worker command."""
        session = await self._get_session()
        return await session.apply_query(request)

    async def run_query(self, request: QueryRowRequest) -> QueryRunResult:
        """Store one SQL result over the selected source and return its first block."""
        session = await self._get_session()
        return await session.run_query(request)

    async def fetch_query_rows(self, request: SnapshotRowRequest) -> RowBlock:
        """Read a row block from a stored demo query result."""
        session = await self._get_session()
        return await session.fetch_query_rows(request)

    async def fetch_query_json(self, request: SnapshotRowRequest) -> SnapshotJsonPage:
        """Read formatted JSON from a stored demo query result."""
        session = await self._get_session()
        return await session.fetch_query_json(request)

    async def fetch_query_export(self, format: ExportFormat, request: SnapshotExportRequest) -> SnapshotExportResult:
        """Export a stored demo query result in the selected format."""
        session = await self._get_session()
        return await session.fetch_query_export(format, request)

    async def fetch_query_values(self, request: SnapshotValuesRequest) -> ValueOptionsResult:
        """Read picker choices from a stored demo query result."""
        session = await self._get_session()
        return await session.fetch_query_values(request)

    async def close(self) -> None:
        """Close the current worker when the demo API shuts down."""
        async with self._start_lock:
            session, self._session = self._session, None
            if session is not None:
                await session.close()

    async def _get_session(self) -> ContainerWorkerSession:
        """Reuse a running container or replace one that has stopped."""
        async with self._start_lock:
            if self._session is not None and self._session.is_running:
                return self._session
            if self._session is not None:
                await self._session.close()
            session = ContainerWorkerSession(
                self._path, image=self._image, limits=self._limits, reader=file_reader_from_filename(self._path.name)
            )
            try:
                await session.start()
            except (WorkerProcessError, WorkerTimeoutError):
                raise
            except OSError as error:
                raise WorkerProcessError("Could not start example row worker") from error
            self._session = session
            return session
