"""Async HTTP client for the host-only file-worker supervisor.

`SupervisorHttpClient` keeps Docker access out of the public API process by
sending typed file and workbook commands over loopback `SupervisorTransport`
and translating private HTTP errors back into domain and worker exceptions.
"""

import httpx2
from pydantic import BaseModel, TypeAdapter, ValidationError

from rowside.domain.excel_export import ExcelExportError, ExcelExportFailure
from rowside.domain.export import ExportFormat
from rowside.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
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
    WorkbookError,
    WorkbookFailure,
    WorkbookInspection,
    WorkbookPreview,
    WorkbookPreviewRequest,
    WorkbookSelection,
)
from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.errors import SupervisorOpenRejectedError as SupervisorOpenRejectedError
from rowside.worker.errors import SupervisorSourceRejectedError as SupervisorSourceRejectedError
from rowside.worker.errors import (
    UnknownSupervisorSessionError,
    WorkerProcessError,
    WorkerTimeoutError,
)
from rowside.worker.session import DEFAULT_TIMEOUT_SECONDS
from rowside.worker.supervisor.models import ExpiredWorkerResource, OpenWorkerRequest, OpenWorkerResponse
from rowside.worker.supervisor.transport import TRANSPORT_MARGIN_SECONDS, SupervisorTransport

_VALUE_OPTIONS: TypeAdapter[ValueOptionsResult] = TypeAdapter(ValueOptionsResult)
_RESPONSE_HEADROOM_BYTES = 1024


class SupervisorHttpClient:
    """Loopback HTTP client for supervised file-worker sessions.

    Caps responses at `limits.max_response_bytes + 1024`; exceeding that cap
    raises `WorkerOutputTooLargeError`. Adds `TRANSPORT_MARGIN_SECONDS` (30s)
    on top of each command's worker deadline: `DEFAULT_TIMEOUT_SECONDS` by
    default, `WORKBOOK_PREVIEW_TIMEOUT` for catalog and preview,
    `WORKBOOK_IMPORT_TIMEOUT` for import and inspect,
    `DEFAULT_TIMEOUT_SECONDS + WORKBOOK_IMPORT_TIMEOUT` for workbook
    `apply_query`, and `limits.export_timeout_seconds` for export.

    On `open`, HTTP 415 raises `SupervisorSourceRejectedError` and any other
    error status (`>= 400`) raises `SupervisorOpenRejectedError`. On session
    commands, structured error bodies map to `WorkbookError`, `ExcelExportError`
    (413/422), and `UnknownSqlSnapshotError` or `UnknownSupervisorSessionError`
    (410 by `code`). Remaining HTTP failures map to `SqlSnapshotTooLargeError`
    (413), `InvalidSqlError` (422), `WorkerTimeoutError` (504), or
    `WorkerProcessError` for other unexpected statuses or invalid JSON. Call
    `aclose` on shutdown.
    """

    def __init__(
        self,
        base_url: str,
        *,
        api_token: str,
        limits: WorkerLimits | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        """Create a loopback transport authenticated with `api_token`.

        Raises `ValueError` if `base_url` is not a plain loopback HTTP origin
        or `api_token` fails `require_supervisor_token`.
        """
        self._limits = limits if limits is not None else WorkerLimits()
        self._max_response_bytes = self._limits.max_response_bytes + _RESPONSE_HEADROOM_BYTES
        self._transport = SupervisorTransport(base_url, api_token=api_token, transport=transport)

    async def open(self, source_key: str, reader: FileReader) -> str:
        """Ask the supervisor to bind one private source to a worker."""
        request = OpenWorkerRequest(source_key=source_key, reader=reader)
        body = await self._send("POST", "/internal/workers", payload=request)
        return _parse_response(OpenWorkerResponse, body).session_id

    async def fetch_schema(self, session_id: str, *, dataset_id: str | None = None) -> ResultSchema:
        """Read columns from a supervised worker."""
        body = await self._send(
            "GET",
            f"/internal/workers/{session_id}/schema",
            params={"dataset_id": dataset_id} if dataset_id is not None else None,
        )
        return _parse_response(ResultSchema, body)

    async def workbook_catalog(self, session_id: str) -> WorkbookCatalog:
        """Discover worksheets and native Tables."""
        body = await self._send(
            "GET", f"/internal/workers/{session_id}/workbook", timeout_seconds=WORKBOOK_PREVIEW_TIMEOUT
        )
        return _parse_response(WorkbookCatalog, body)

    async def workbook_preview(self, session_id: str, request: WorkbookPreviewRequest) -> WorkbookPreview:
        """Read a bounded worksheet window."""
        body = await self._send(
            "POST",
            f"/internal/workers/{session_id}/workbook/preview",
            payload=request,
            timeout_seconds=WORKBOOK_PREVIEW_TIMEOUT,
        )
        return _parse_response(WorkbookPreview, body)

    async def workbook_import(self, session_id: str, request: WorkbookSelection) -> WorkbookDataset:
        """Allow the full import deadline plus HTTP transport margin."""
        body = await self._send(
            "POST",
            f"/internal/workers/{session_id}/workbook/select",
            payload=request,
            timeout_seconds=WORKBOOK_IMPORT_TIMEOUT,
        )
        return _parse_response(WorkbookDataset, body)

    async def workbook_inspect(self, session_id: str, request: WorkbookSelection) -> WorkbookInspection:
        """Allow a full selection scan before confirmation."""
        body = await self._send(
            "POST",
            f"/internal/workers/{session_id}/workbook/inspect",
            payload=request,
            timeout_seconds=WORKBOOK_IMPORT_TIMEOUT,
        )
        return _parse_response(WorkbookInspection, body)

    async def apply_query(self, session_id: str, request: QueryApplyRequest) -> QueryApplyResult:
        """Allow selection scanning and SQL execution in one request."""
        body = await self._send(
            "POST",
            f"/internal/workers/{session_id}/query/apply",
            payload=request,
            timeout_seconds=DEFAULT_TIMEOUT_SECONDS + (WORKBOOK_IMPORT_TIMEOUT if request.workbook else 0),
        )
        return _parse_response(QueryApplyResult, body)

    async def run_query(self, session_id: str, request: QueryRowRequest) -> QueryRunResult:
        """Materialize SQL once inside the assigned worker."""
        body = await self._send("POST", f"/internal/workers/{session_id}/query/run", payload=request)
        return _parse_response(QueryRunResult, body)

    async def fetch_query_rows(self, session_id: str, request: SnapshotRowRequest) -> RowBlock:
        """Page a stored query result."""
        body = await self._send("POST", f"/internal/workers/{session_id}/query/rows", payload=request)
        return _parse_response(RowBlock, body)

    async def fetch_query_json(self, session_id: str, request: SnapshotRowRequest) -> SnapshotJsonPage:
        """Page formatted JSON from a stored query result."""
        body = await self._send("POST", f"/internal/workers/{session_id}/query/json", payload=request)
        return _parse_response(SnapshotJsonPage, body)

    async def fetch_query_export(
        self, session_id: str, format: ExportFormat, request: SnapshotExportRequest
    ) -> SnapshotExportResult:
        """Export a complete stored query result in the selected format."""
        body = await self._send(
            "POST",
            f"/internal/workers/{session_id}/query/export/{format}",
            payload=request,
            timeout_seconds=self._limits.export_timeout_seconds,
        )
        return _parse_response(SnapshotExportResult, body)

    async def fetch_query_values(self, session_id: str, request: SnapshotValuesRequest) -> ValueOptionsResult:
        """Read string choices from a stored query result."""
        body = await self._send("POST", f"/internal/workers/{session_id}/query/values", payload=request)
        try:
            return _VALUE_OPTIONS.validate_json(body)
        except ValidationError:
            raise WorkerProcessError("Supervisor returned invalid string choices") from None

    async def close(self, session_id: str) -> None:
        """Release the worker and its private source file."""
        await self._send("DELETE", f"/internal/workers/{session_id}")

    async def aclose(self) -> None:
        """Close the internal HTTP connection pool."""
        await self._transport.aclose()

    async def _send(
        self,
        method: str,
        path: str,
        *,
        payload: BaseModel | None = None,
        timeout_seconds: float | None = None,
        params: dict[str, str] | None = None,
    ) -> bytes:
        """Allow transport margin beyond the worker budget and bound the response."""
        response = await self._transport.send(
            method,
            path,
            payload=payload,
            params=params,
            timeout_seconds=(DEFAULT_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds)
            + TRANSPORT_MARGIN_SECONDS,
            max_response_bytes=self._max_response_bytes,
        )
        if path == "/internal/workers" and response.status_code == 415:
            raise SupervisorSourceRejectedError("Assigned file cannot be previewed")
        if path == "/internal/workers" and response.status_code >= 400:
            raise SupervisorOpenRejectedError("Supervisor rejected worker startup")
        _raise_for_status(response.status_code, response.body)
        if response.status_code != (204 if method == "DELETE" else 200):
            raise WorkerProcessError("Supervisor returned an unexpected response status")
        return response.body


def _parse_response[Model: BaseModel](model: type[Model], body: bytes) -> Model:
    """Validate a bounded supervisor response before using it."""
    try:
        return model.model_validate_json(body)
    except ValidationError:
        raise WorkerProcessError("Supervisor returned an invalid response") from None


def _raise_for_status(status: int, body: bytes) -> None:
    """Translate private HTTP failures into worker-facing error types."""
    if status < 400:
        return
    try:
        workbook_failure = WorkbookFailure.model_validate_json(body)
    except ValidationError:
        pass
    else:
        raise WorkbookError(workbook_failure.reason, workbook_failure.detail)
    if status in (413, 422):
        try:
            failure = ExcelExportFailure.model_validate_json(body)
        except ValidationError:
            pass
        else:
            raise ExcelExportError(failure.reason)
    if status == 410:
        try:
            code = ExpiredWorkerResource.model_validate_json(body).code
        except ValidationError:
            raise WorkerProcessError("Supervisor returned an invalid expiry response") from None
        if code == "unknown_result":
            raise UnknownSqlSnapshotError("SQL result expired; run the query again")
        raise UnknownSupervisorSessionError("Worker session expired")
    if status == 413:
        raise SqlSnapshotTooLargeError("Query result exceeds the preview limit")
    if status == 422:
        raise InvalidSqlError("Invalid SQL or column")
    if status == 504:
        raise WorkerTimeoutError("Row worker timed out")
    raise WorkerProcessError("Row worker supervisor unavailable")
