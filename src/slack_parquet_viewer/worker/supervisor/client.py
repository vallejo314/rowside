"""Call the host-only worker supervisor without exposing Docker to the API."""

from urllib.parse import urlsplit

import httpx2
from pydantic import BaseModel, TypeAdapter, ValidationError

from slack_parquet_viewer.domain.excel_export import ExcelExportError, ExcelExportFailure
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
from slack_parquet_viewer.domain.source_reader import FileReader
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.domain.workbook import (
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
from slack_parquet_viewer.domain.worker_limits import WorkerLimits
from slack_parquet_viewer.worker.errors import SupervisorOpenRejected as SupervisorOpenRejected
from slack_parquet_viewer.worker.errors import SupervisorSourceRejected as SupervisorSourceRejected
from slack_parquet_viewer.worker.errors import (
    UnknownSupervisorSession,
    WorkerOutputTooLargeError,
    WorkerProcessError,
    WorkerTimeoutError,
)
from slack_parquet_viewer.worker.session import DEFAULT_TIMEOUT_SECONDS
from slack_parquet_viewer.worker.supervisor.models import ExpiredWorkerResource, OpenWorkerRequest, OpenWorkerResponse

_VALUE_OPTIONS: TypeAdapter[ValueOptionsResult] = TypeAdapter(ValueOptionsResult)
_TRANSPORT_MARGIN_SECONDS = 30


class SupervisorHttpClient:
    """Use one authenticated async HTTP connection pool for worker requests."""

    def __init__(
        self,
        base_url: str,
        *,
        api_token: str,
        limits: WorkerLimits | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        """Require a loopback supervisor URL and a separate private token."""
        _require_loopback_url(base_url)
        if len(api_token) < 32:
            raise ValueError("Supervisor API token must contain at least 32 characters")
        self._limits = limits if limits is not None else WorkerLimits()
        self._max_response_bytes = self._limits.max_response_bytes + 1024
        self._client = httpx2.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_token}"},
            timeout=DEFAULT_TIMEOUT_SECONDS + _TRANSPORT_MARGIN_SECONDS,
            transport=transport,
            trust_env=False,
        )

    async def open(self, source_key: str, reader: FileReader) -> str:
        """Ask the supervisor to bind one private source to a worker."""
        request = OpenWorkerRequest(source_key=source_key, reader=reader)
        body = await self._send("POST", "/internal/workers", payload=request)
        return self._parse(OpenWorkerResponse, body).session_id

    async def fetch_schema(self, session_id: str, *, dataset_id: str | None = None) -> ResultSchema:
        """Read columns from a supervised worker."""
        suffix = "" if dataset_id is None else f"?dataset_id={dataset_id}"
        body = await self._send("GET", f"/internal/workers/{session_id}/schema{suffix}")
        return self._parse(ResultSchema, body)

    async def workbook_catalog(self, session_id: str) -> WorkbookCatalog:
        """Discover worksheets and native Tables."""
        body = await self._send(
            "GET", f"/internal/workers/{session_id}/workbook", timeout_seconds=WORKBOOK_PREVIEW_TIMEOUT
        )
        return self._parse(WorkbookCatalog, body)

    async def workbook_preview(self, session_id: str, request: WorkbookPreviewRequest) -> WorkbookPreview:
        """Read a bounded worksheet window."""
        body = await self._send(
            "POST",
            f"/internal/workers/{session_id}/workbook/preview",
            payload=request,
            timeout_seconds=WORKBOOK_PREVIEW_TIMEOUT,
        )
        return self._parse(WorkbookPreview, body)

    async def workbook_import(self, session_id: str, request: WorkbookSelection) -> WorkbookDataset:
        """Allow the full import deadline plus HTTP transport margin."""
        body = await self._send(
            "POST",
            f"/internal/workers/{session_id}/workbook/select",
            payload=request,
            timeout_seconds=WORKBOOK_IMPORT_TIMEOUT,
        )
        return self._parse(WorkbookDataset, body)

    async def workbook_inspect(self, session_id: str, request: WorkbookSelection) -> WorkbookInspection:
        """Allow a full selection scan before confirmation."""
        body = await self._send(
            "POST",
            f"/internal/workers/{session_id}/workbook/inspect",
            payload=request,
            timeout_seconds=WORKBOOK_IMPORT_TIMEOUT,
        )
        return self._parse(WorkbookInspection, body)

    async def apply_query(self, session_id: str, request: QueryApplyRequest) -> QueryApplyResult:
        """Allow selection scanning and SQL execution in one request."""
        body = await self._send(
            "POST",
            f"/internal/workers/{session_id}/query/apply",
            payload=request,
            timeout_seconds=DEFAULT_TIMEOUT_SECONDS + (WORKBOOK_IMPORT_TIMEOUT if request.workbook else 0),
        )
        return self._parse(QueryApplyResult, body)

    async def run_query(self, session_id: str, request: QueryRowRequest) -> QueryRunResult:
        """Materialize SQL once inside the assigned worker."""
        body = await self._send("POST", f"/internal/workers/{session_id}/query/run", payload=request)
        return self._parse(QueryRunResult, body)

    async def fetch_query_rows(self, session_id: str, request: SnapshotRowRequest) -> RowBlock:
        """Page a stored query result."""
        body = await self._send("POST", f"/internal/workers/{session_id}/query/rows", payload=request)
        return self._parse(RowBlock, body)

    async def fetch_query_json(self, session_id: str, request: SnapshotRowRequest) -> SnapshotJsonPage:
        """Page formatted JSON from a stored query result."""
        body = await self._send("POST", f"/internal/workers/{session_id}/query/json", payload=request)
        return self._parse(SnapshotJsonPage, body)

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
        return self._parse(SnapshotExportResult, body)

    async def fetch_query_values(self, session_id: str, request: SnapshotValuesRequest) -> ValueOptionsResult:
        """Read string choices from a stored query result."""
        body = await self._send("POST", f"/internal/workers/{session_id}/query/values", payload=request)
        try:
            return _VALUE_OPTIONS.validate_json(body)
        except ValidationError as error:
            raise WorkerProcessError("Supervisor returned invalid string choices") from error

    async def close(self, session_id: str) -> None:
        """Release the worker and its private source file."""
        await self._send("DELETE", f"/internal/workers/{session_id}")

    async def aclose(self) -> None:
        """Close the internal HTTP connection pool."""
        await self._client.aclose()

    async def _send(
        self, method: str, path: str, *, payload: BaseModel | None = None, timeout_seconds: float | None = None
    ) -> bytes:
        """Allow transport margin beyond the worker budget and bound the response."""
        try:
            async with self._client.stream(
                method,
                path,
                json=payload.model_dump(mode="json") if payload is not None else None,
                timeout=(DEFAULT_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds)
                + _TRANSPORT_MARGIN_SECONDS,
            ) as response:
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > self._max_response_bytes:
                        raise WorkerOutputTooLargeError("Supervisor response exceeds the byte limit")
                if path == "/internal/workers" and response.status_code == 415:
                    raise SupervisorSourceRejected("Assigned file cannot be previewed")
                if path == "/internal/workers" and response.status_code >= 400:
                    raise SupervisorOpenRejected("Supervisor rejected worker startup")
                _raise_for_status(response.status_code, bytes(body))
                return bytes(body)
        except httpx2.TimeoutException as error:
            raise WorkerTimeoutError("Supervisor request timed out") from error
        except httpx2.RequestError as error:
            raise WorkerProcessError("Could not contact row worker supervisor") from error

    def _parse[Model: BaseModel](self, model: type[Model], body: bytes) -> Model:
        """Validate a bounded supervisor response before using it."""
        try:
            return model.model_validate_json(body)
        except ValidationError as error:
            raise WorkerProcessError("Supervisor returned an invalid response") from error


def _require_loopback_url(base_url: str) -> None:
    """Keep the unencrypted pilot supervisor connection on this host."""
    try:
        parts = urlsplit(base_url)
        valid = (
            parts.scheme == "http"
            and parts.hostname in ("127.0.0.1", "localhost", "::1")
            and parts.port is not None
            and parts.path in ("", "/")
            and not parts.query
            and not parts.fragment
            and parts.username is None
            and parts.password is None
        )
    except ValueError as error:
        raise ValueError("Supervisor URL must be a plain loopback HTTP origin") from error
    if not valid:
        raise ValueError("Supervisor URL must be a plain loopback HTTP origin")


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
        except ValidationError as error:
            raise WorkerProcessError("Supervisor returned an invalid expiry response") from error
        if code == "unknown_result":
            raise UnknownSqlSnapshotError("SQL result expired; run the query again")
        raise UnknownSupervisorSession("Worker session expired")
    if status == 413:
        raise SqlSnapshotTooLargeError("Query result exceeds the preview limit")
    if status == 422:
        raise InvalidSqlError("Invalid SQL or column")
    if status == 504:
        raise WorkerTimeoutError("Row worker timed out")
    raise WorkerProcessError("Row worker supervisor unavailable")
