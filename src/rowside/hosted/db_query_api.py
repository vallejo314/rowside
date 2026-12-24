"""FastAPI router (`create_database_query_router`) and protocol (`DatabaseWorkerClient`) for database queries.

Exposes catalog inspection, SQL execution, Table/JSON paging, filter value
choices, and one-time export downloads for PostgreSQL and StarRocks resources.
Every authenticated route rechecks the caller's resource grant in
`DatabaseResourceRegistry` before calling the private supervisor.
"""

from typing import Annotated, Protocol
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, TypeAdapter, ValidationError

from rowside.auth.api import database_identity_from_authorization
from rowside.auth.viewer_sessions import DatabaseSessionIdentity, ViewerSessions
from rowside.domain.db_query import (
    DatabaseCatalog,
    DatabaseExportRequest,
    DatabasePageRequest,
    DatabaseRunRequest,
    DatabaseValuesRequest,
)
from rowside.domain.db_resource import DatabaseResource, DatabaseResourceRegistry
from rowside.domain.export import ExportFormat
from rowside.domain.export_download import (
    ExportDownloadTickets,
    ExportLink,
    InvalidExportDownloadError,
)
from rowside.domain.query_session import QueryRunResult, SnapshotExportResult, SnapshotJsonPage
from rowside.domain.row_block import RowBlock
from rowside.domain.row_request import RowRequest
from rowside.domain.string_filter import ValueOptionsResult
from rowside.domain.viewer_publication import ViewerOperationSupersededError, ViewerPublication
from rowside.domain.worker_limits import MIB, WorkerLimits
from rowside.export_response import export_download_response, export_preparation_errors
from rowside.worker.db_protocol import DatabaseOperation, DatabaseWorkerRequest, DatabaseWorkerResponse
from rowside.worker.errors import WorkerProcessError, WorkerTimeoutError

_VALUE_OPTIONS: TypeAdapter[ValueOptionsResult] = TypeAdapter(ValueOptionsResult)


class _ValueResult(BaseModel):
    """Validate a picker response before mapping its tagged variant."""

    kind: str
    values: tuple[str | None, ...] | None = None


class DatabaseWorkerClient(Protocol):
    """Minimal supervisor transport interface used by database query routes."""

    async def execute(self, resource_id: str, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        """Return a correlated private worker response."""

    async def aclose(self) -> None:
        """Release the private transport."""


def create_database_query_router(
    sessions: ViewerSessions,
    registry: DatabaseResourceRegistry,
    client: DatabaseWorkerClient,
    *,
    limits: WorkerLimits | None = None,
    pending_export_mib: int = 32,
) -> APIRouter:
    """Build routes for database catalog, SQL queries, paging, and exports.

    Mounts `/database/{resource_id}/catalog` and
    `/database/query/{run,rows,json,values,export/{format},download/{format}/{ticket}}`.
    All routes except the single-use download endpoint verify the database
    bearer session and recheck `registry.require(...)` (returning HTTP 404 when
    access is missing or revoked).

    Query publication and pending export tickets are scoped per
    `(session_id, resource_id)` so a newer run on one database supersedes older
    runs on that same database (HTTP 409) without disrupting other resources in
    the session. Worker errors map to structured `{"code", "message"}` HTTP
    responses (403, 409, 410, 413, 422, 502, 503, 504), and download tickets
    are single-use (HTTP 410 if expired or already redeemed).
    """
    router = APIRouter(tags=["database-query"])
    limits = limits if limits is not None else WorkerLimits()
    downloads = ExportDownloadTickets(
        max_export_bytes=limits.max_export_bytes, max_pending_bytes=pending_export_mib * MIB
    )
    publication = ViewerPublication()

    async def identity(authorization: str | None = Header(default=None)) -> DatabaseSessionIdentity:
        return database_identity_from_authorization(authorization, sessions)

    def authorized(resource_id: str, viewer: DatabaseSessionIdentity) -> DatabaseResource:
        try:
            return registry.require(resource_id, viewer.scope.team_id, viewer.scope.user_id)
        except LookupError as error:
            raise HTTPException(status_code=404, detail="Database resource is unavailable") from error

    async def execute[Result: BaseModel](
        resource: DatabaseResource,
        viewer: DatabaseSessionIdentity,
        operation: DatabaseOperation,
        model: type[Result],
        **payload: object,
    ) -> Result:
        request = DatabaseWorkerRequest.model_validate(
            {
                "request_id": uuid4().hex,
                "owner": viewer.session_id,
                "viewer_key": f"{viewer.scope.team_id}:{viewer.scope.user_id}",
                "operation": operation,
                **payload,
            }
        )
        try:
            response = await client.execute(resource.id, request)
        except WorkerTimeoutError as error:
            raise HTTPException(
                status_code=504, detail={"code": "timeout", "message": "Database reader timed out"}
            ) from error
        except WorkerProcessError as error:
            raise HTTPException(
                status_code=503, detail={"code": "source_unavailable", "message": "Database reader is unavailable"}
            ) from error
        if response.error is not None:
            status = {
                "invalid_sql": 422,
                "result_too_large": 413,
                "expired_result": 410,
                "timeout": 504,
                "cancelled": 409,
                "source_unavailable": 503,
                "access_denied": 403,
                "capacity": 503,
                "internal": 502,
            }[response.error]
            raise HTTPException(
                status_code=status, detail={"code": response.error, "message": response.detail or response.error}
            )
        try:
            return model.model_validate(response.result)
        except ValidationError as error:
            raise HTTPException(
                status_code=502, detail={"code": "internal", "message": "Database reader returned an invalid response"}
            ) from error

    @router.get("/database/{resource_id}/catalog")
    async def catalog(
        resource_id: str, viewer: Annotated[DatabaseSessionIdentity, Depends(identity)]
    ) -> DatabaseCatalog:
        """List granted database metadata without exposing the host or credentials."""
        return await execute(authorized(resource_id, viewer), viewer, "metadata", DatabaseCatalog)

    @router.post("/database/query/run")
    async def run(
        request: DatabaseRunRequest, viewer: Annotated[DatabaseSessionIdentity, Depends(identity)]
    ) -> QueryRunResult:
        """Materialize one read query and return its first page."""
        resource = authorized(request.resource_id, viewer)
        owner = _download_owner(viewer.session_id, resource.id)
        attempt = publication.begin_query(owner, None)
        rows = RowRequest(
            start_row=request.start_row, end_row=request.end_row, sorts=request.sorts, filters=request.filters
        )
        result = await execute(resource, viewer, "run", QueryRunResult, sql=request.sql, rows=rows)
        try:
            publication.publish_query(owner, attempt)
        except ViewerOperationSupersededError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        downloads.activate_result(owner, result.result_id)
        return result

    @router.post("/database/query/rows")
    async def rows(
        request: DatabasePageRequest, viewer: Annotated[DatabaseSessionIdentity, Depends(identity)]
    ) -> RowBlock:
        """Page a frozen result owned by this viewer and resource."""
        return await execute(authorized(request.resource_id, viewer), viewer, "rows", RowBlock, page=request)

    @router.post("/database/query/json")
    async def json_page(
        request: DatabasePageRequest, viewer: Annotated[DatabaseSessionIdentity, Depends(identity)]
    ) -> SnapshotJsonPage:
        """Read complete JSON cells from the frozen result."""
        return await execute(authorized(request.resource_id, viewer), viewer, "json", SnapshotJsonPage, page=request)

    @router.post("/database/query/values")
    async def values(
        request: DatabaseValuesRequest, viewer: Annotated[DatabaseSessionIdentity, Depends(identity)]
    ) -> ValueOptionsResult:
        """Read filter choices from one owned result column."""
        result = await execute(authorized(request.resource_id, viewer), viewer, "values", _ValueResult, values=request)
        try:
            return _VALUE_OPTIONS.validate_python(result.model_dump(exclude_none=True))
        except ValidationError as error:
            raise HTTPException(
                status_code=502, detail={"code": "internal", "message": "Database reader returned invalid choices"}
            ) from error

    @router.post("/database/query/export/{format}")
    async def export(
        format: ExportFormat,
        request: DatabaseExportRequest,
        viewer: Annotated[DatabaseSessionIdentity, Depends(identity)],
        http_request: Request,
    ) -> ExportLink:
        """Prepare a one-time export ticket after rechecking source access."""
        resource = authorized(request.resource_id, viewer)

        async def produce() -> bytes:
            result = await execute(resource, viewer, "export", SnapshotExportResult, export=request, format=format)
            return result.content

        with export_preparation_errors(
            capacity_detail="Too many pending downloads",
            size_detail="Export exceeds the size limit",
            superseded_detail="Result or export was replaced",
        ):
            ticket = await downloads.prepare(
                _download_owner(viewer.session_id, resource.id), request.result_id, format, produce
            )
        return ExportLink(
            download_path=http_request.url_for("download_database_export", format=format, ticket=ticket).path,
            expires_in_seconds=downloads.ttl_seconds,
        )

    @router.get("/database/query/download/{format}/{ticket}", name="download_database_export")
    async def download(format: ExportFormat, ticket: str) -> Response:
        """Consume a single-use export ticket."""
        try:
            _result_id, content = downloads.consume(ticket, format=format)
        except InvalidExportDownloadError as error:
            raise HTTPException(status_code=410, detail="Download expired or already used") from error
        return export_download_response(format, content)

    return router


def _download_owner(session_id: str, resource_id: str) -> str:
    """Keep each resource's current export independent within one viewer session."""
    return f"{session_id}:{resource_id}"
