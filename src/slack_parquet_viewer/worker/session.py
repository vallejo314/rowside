"""Exchange bounded requests with one isolated worker."""

import asyncio
import math
from abc import ABC, abstractmethod
from types import TracebackType
from typing import Self, assert_never

from pydantic import BaseModel, ValidationError

from slack_parquet_viewer.domain.excel_export import ExcelExportError, ExcelExportReason
from slack_parquet_viewer.domain.export import ExportFormat
from slack_parquet_viewer.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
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
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.domain.workbook import (
    WORKBOOK_IMPORT_TIMEOUT,
    WORKBOOK_PREVIEW_TIMEOUT,
    WorkbookCatalog,
    WorkbookDataset,
    WorkbookError,
    WorkbookInspection,
    WorkbookPreview,
    WorkbookPreviewRequest,
    WorkbookSelection,
)
from slack_parquet_viewer.domain.worker_limits import DEFAULT_EXPORT_TIMEOUT_SECONDS
from slack_parquet_viewer.worker.errors import InvalidSourceError as InvalidSourceError
from slack_parquet_viewer.worker.errors import WorkerOutputTooLargeError as WorkerOutputTooLargeError
from slack_parquet_viewer.worker.errors import WorkerProcessError as WorkerProcessError
from slack_parquet_viewer.worker.errors import WorkerTimeoutError as WorkerTimeoutError
from slack_parquet_viewer.worker.protocol import (
    WorkerErrorResponse,
    WorkerQueryApplyRequest,
    WorkerQueryRunRequest,
    WorkerSchemaRequest,
    WorkerSnapshotExportRequest,
    WorkerSnapshotJsonRequest,
    WorkerSnapshotRowsRequest,
    WorkerSnapshotValuesRequest,
    WorkerValuesResponse,
    WorkerWorkbookCatalogRequest,
    WorkerWorkbookImportRequest,
    WorkerWorkbookInspectRequest,
    WorkerWorkbookPreviewRequest,
)

DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_TIMEOUT_SECONDS = 600.0


class WorkerSession(ABC):
    """Serialize typed requests through one reusable worker connection."""

    def __init__(
        self,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        export_timeout_seconds: float = DEFAULT_EXPORT_TIMEOUT_SECONDS,
    ) -> None:
        """Validate the default request deadline without starting a child."""
        self._timeout_seconds = _validate_timeout(timeout_seconds)
        self._export_timeout_seconds = _validate_timeout(export_timeout_seconds)
        self._lock = asyncio.Lock()
        self._closed = False

    @property
    @abstractmethod
    def is_running(self) -> bool:
        """Report whether the session has an attached worker."""

    @abstractmethod
    async def start(self) -> Self:
        """Start the isolated child and complete its protocol handshake."""

    async def __aenter__(self) -> Self:
        """Start the worker when entering an async context."""
        return await self.start()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close the worker when the async context exits."""
        await self.close()

    async def fetch_schema(
        self, *, dataset_id: str | None = None, timeout_seconds: float | None = None
    ) -> ResultSchema:
        """Read the assigned source's columns through the worker."""
        return await self._request(
            WorkerSchemaRequest(dataset_id=dataset_id), ResultSchema, timeout_seconds=timeout_seconds
        )

    async def workbook_catalog(self) -> WorkbookCatalog:
        """Discover workbook choices without creating data."""
        return await self._request(
            WorkerWorkbookCatalogRequest(), WorkbookCatalog, timeout_seconds=WORKBOOK_PREVIEW_TIMEOUT
        )

    async def workbook_preview(self, request: WorkbookPreviewRequest) -> WorkbookPreview:
        """Read a small coordinate window under the preview deadline."""
        return await self._request(
            WorkerWorkbookPreviewRequest(request=request), WorkbookPreview, timeout_seconds=WORKBOOK_PREVIEW_TIMEOUT
        )

    async def workbook_import(self, request: WorkbookSelection) -> WorkbookDataset:
        """Validate and materialize a complete bounded selection."""
        return await self._request(
            WorkerWorkbookImportRequest(request=request), WorkbookDataset, timeout_seconds=WORKBOOK_IMPORT_TIMEOUT
        )

    async def workbook_inspect(self, request: WorkbookSelection) -> WorkbookInspection:
        """Inspect the full selected range before user confirmation."""
        return await self._request(
            WorkerWorkbookInspectRequest(request=request), WorkbookInspection, timeout_seconds=WORKBOOK_IMPORT_TIMEOUT
        )

    async def apply_query(self, request: QueryApplyRequest) -> QueryApplyResult:
        """Roll back new workbook imports if SQL or response encoding fails."""
        return await self._request(
            WorkerQueryApplyRequest(request=request),
            QueryApplyResult,
            timeout_seconds=min(
                MAX_TIMEOUT_SECONDS, self._timeout_seconds + (WORKBOOK_IMPORT_TIMEOUT if request.workbook else 0)
            ),
        )

    async def run_query(self, request: QueryRowRequest, *, timeout_seconds: float | None = None) -> QueryRunResult:
        """Run a SELECT once and return its result ID with the first block."""
        return await self._request(
            WorkerQueryRunRequest(request=request), QueryRunResult, timeout_seconds=timeout_seconds
        )

    async def fetch_query_rows(self, request: SnapshotRowRequest, *, timeout_seconds: float | None = None) -> RowBlock:
        """Fetch one block from a stored SQL result."""
        return await self._request(
            WorkerSnapshotRowsRequest(request=request), RowBlock, timeout_seconds=timeout_seconds
        )

    async def fetch_query_json(
        self, request: SnapshotRowRequest, *, timeout_seconds: float | None = None
    ) -> SnapshotJsonPage:
        """Fetch formatted JSON rows from a stored SQL result."""
        return await self._request(
            WorkerSnapshotJsonRequest(request=request), SnapshotJsonPage, timeout_seconds=timeout_seconds
        )

    async def fetch_query_export(
        self, format: ExportFormat, request: SnapshotExportRequest, *, timeout_seconds: float | None = None
    ) -> SnapshotExportResult:
        """Export a complete stored SQL result in the selected format."""
        return await self._request(
            WorkerSnapshotExportRequest(format=format, request=request),
            SnapshotExportResult,
            timeout_seconds=self._export_timeout_seconds if timeout_seconds is None else timeout_seconds,
        )

    async def fetch_query_values(
        self, request: SnapshotValuesRequest, *, timeout_seconds: float | None = None
    ) -> ValueOptionsResult:
        """Read string choices from a stored SQL result."""
        response = await self._request(
            WorkerSnapshotValuesRequest(request=request), WorkerValuesResponse, timeout_seconds=timeout_seconds
        )
        return response.result

    async def close(self) -> None:
        """Stop the child and release its resources."""
        async with self._lock:
            await self._stop()

    async def _request[ResponseModel: BaseModel](
        self,
        command: BaseModel,
        response_model: type[ResponseModel],
        *,
        timeout_seconds: float | None,
    ) -> ResponseModel:
        """Serialize a worker request and include lock wait in its deadline."""
        deadline = self._timeout_seconds if timeout_seconds is None else _validate_timeout(timeout_seconds)
        deadline_at = asyncio.get_running_loop().time() + deadline
        acquired = False
        try:
            async with asyncio.timeout_at(deadline_at):
                acquired = await self._lock.acquire()
        except TimeoutError as error:
            if acquired:
                self._lock.release()
            raise WorkerTimeoutError("Row worker request waited too long for its session") from error
        try:
            if not self.is_running:
                raise WorkerProcessError("Row worker is not running")
            try:
                async with asyncio.timeout_at(deadline_at):
                    await self._write_line(command.model_dump_json())
                    response = await self._read_line()
            except TimeoutError as error:
                await self._stop()
                raise WorkerTimeoutError("Row worker exceeded its deadline") from error
            except asyncio.CancelledError:
                await self._stop()
                raise
            except (BrokenPipeError, ConnectionResetError, ValueError) as error:
                await self._stop()
                raise WorkerProcessError("Row worker communication failed") from error
            except WorkerProcessError:
                await self._stop()
                raise
            if not response:
                await self._stop()
                raise WorkerProcessError("Row worker exited before responding")
            try:
                return response_model.model_validate_json(response)
            except ValidationError as error:
                try:
                    worker_error = WorkerErrorResponse.model_validate_json(response)
                except ValidationError:
                    await self._stop()
                    raise WorkerProcessError("Row worker returned an invalid block") from error
                if worker_error.code == "invalid_sql":
                    raise InvalidSqlError(worker_error.detail or "Could not run SQL") from error
                if worker_error.code == "invalid_workbook":
                    failure = worker_error.workbook_failure
                    if failure is None:
                        raise WorkerProcessError("Row worker returned an invalid workbook failure") from error
                    raise WorkbookError(failure.reason, failure.detail) from error
                if worker_error.code == "invalid_export":
                    try:
                        reason = ExcelExportReason(worker_error.detail or "")
                    except ValueError as invalid_reason:
                        raise WorkerProcessError("Row worker returned an invalid export failure") from invalid_reason
                    raise ExcelExportError(reason) from error
                if worker_error.code == "invalid_source":
                    raise InvalidSourceError("Assigned file cannot be previewed") from error
                if worker_error.code == "result_too_large":
                    raise SqlSnapshotTooLargeError(
                        worker_error.detail or "SQL result is too large to preview"
                    ) from error
                if worker_error.code == "unknown_result":
                    raise UnknownSqlSnapshotError(
                        worker_error.detail or "SQL result expired; run the query again"
                    ) from error
                if worker_error.code == "response_too_large":
                    raise WorkerOutputTooLargeError("Worker response exceeds the byte limit") from error
                assert_never(worker_error.code)
        finally:
            self._lock.release()

    @abstractmethod
    async def _write_line(self, payload: str) -> None:
        """Send one complete request to the attached worker."""

    @abstractmethod
    async def _read_line(self) -> bytes:
        """Read one bounded response from the attached worker."""

    @abstractmethod
    async def _stop(self) -> None:
        """Stop the worker and remove resources owned by this session."""


def _validate_timeout(timeout_seconds: float) -> float:
    """Reject deadlines that are indefinite or longer than ten minutes."""
    if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= MAX_TIMEOUT_SECONDS:
        raise ValueError(f"Worker timeout must be greater than zero and at most {MAX_TIMEOUT_SECONDS:g} seconds")
    return timeout_seconds
