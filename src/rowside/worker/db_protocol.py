"""Wire protocol models and type aliases for database worker containers.

Defines `DatabaseWorkerStart`, `DatabaseWorkerRequest`, `DatabaseWorkerCancel`,
`DatabaseWorkerResponse`, `DatabaseOperation`, `DatabaseWorkerErrorCode`,
`DatabaseSnapshotResult`, and `DatabaseOperationResult` for the
newline-delimited JSON stdin/stdout protocol shared by PostgreSQL and
StarRocks workers. All models freeze fields and reject unknown keys.
"""

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from rowside.domain.db_query import DatabaseCatalog
from rowside.domain.db_resource import (
    CONNECT_HOST_PATTERN,
    RESOURCE_ID_PATTERN,
    DatabaseKind,
    DatabaseTransport,
    validate_database_connection_overrides,
)
from rowside.domain.export import ExportFormat
from rowside.domain.query_request import MAX_SQL_CHARACTERS
from rowside.domain.query_session import (
    QueryRunResult,
    SnapshotExportRequest,
    SnapshotExportResult,
    SnapshotJsonPage,
    SnapshotRowRequest,
    SnapshotValuesRequest,
)
from rowside.domain.row_block import RowBlock
from rowside.domain.row_request import RowRequest
from rowside.domain.string_filter import ValueOptionsResult
from rowside.domain.worker_limits import MIB

type DatabaseOperation = Literal["run", "rows", "json", "values", "export", "metadata"]
type DatabaseWorkerErrorCode = Literal[
    "invalid_sql",
    "result_too_large",
    "expired_result",
    "timeout",
    "cancelled",
    "source_unavailable",
    "access_denied",
    "capacity",
    "internal",
]
type DatabaseSnapshotResult = RowBlock | SnapshotJsonPage | SnapshotExportResult | ValueOptionsResult
type DatabaseOperationResult = DatabaseSnapshotResult | QueryRunResult | DatabaseCatalog


class DatabaseWorkerStart(BaseModel):
    """Receive one supervisor-owned database identity through attached stdin."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    resource_id: str = Field(pattern=RESOURCE_ID_PATTERN)
    kind: DatabaseKind = "postgres"
    host: str
    port: int = Field(ge=1, le=65535)
    connect_host: str | None = Field(default=None, pattern=CONNECT_HOST_PATTERN, max_length=253)
    connect_port: int | None = Field(default=None, ge=1, le=65535)
    ca_cert_path: str | None = Field(default=None, min_length=1, max_length=256)
    database: str
    username: str
    password: SecretStr
    transport: DatabaseTransport
    pool_max: int = Field(default=3, ge=1, le=8)
    max_export_bytes: int = Field(default=32 * MIB, ge=MIB)
    max_response_bytes: int = Field(default=48 * MIB, ge=24 * MIB)
    export_timeout_seconds: int = Field(default=60, ge=1, le=600)

    @model_validator(mode="after")
    def validate_connection_overrides(self) -> Self:
        """Require `verify_full` for forwarder or CA overrides and `connect_host` whenever `connect_port` is set."""
        validate_database_connection_overrides(
            transport=self.transport,
            connect_host=self.connect_host,
            connect_port=self.connect_port,
            has_ca_cert=self.ca_cert_path is not None,
        )
        return self


class DatabaseWorkerRequest(BaseModel):
    """Bind each operation to its authenticated viewer and result owner."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    owner: str = Field(min_length=1, max_length=128)
    viewer_key: str = Field(min_length=1, max_length=128)
    operation: DatabaseOperation
    sql: str | None = Field(default=None, max_length=MAX_SQL_CHARACTERS)
    rows: RowRequest | None = None
    page: SnapshotRowRequest | None = None
    values: SnapshotValuesRequest | None = None
    export: SnapshotExportRequest | None = None
    format: ExportFormat | None = None

    @model_validator(mode="after")
    def require_payload(self) -> Self:
        """Require the exact payload fields for `operation` (`ValueError` otherwise).

        Expected fields: `run` (`sql`, `rows`), `rows`/`json` (`page`),
        `values` (`values`), `export` (`export`, `format`), `metadata` (none).
        """
        present = {
            name for name in ("sql", "rows", "page", "values", "export", "format") if getattr(self, name) is not None
        }
        required = {
            "run": {"sql", "rows"},
            "rows": {"page"},
            "json": {"page"},
            "values": {"values"},
            "export": {"export", "format"},
            "metadata": set(),
        }
        if present != required[self.operation]:
            raise ValueError("Invalid database worker request payload")
        return self


class DatabaseWorkerCancel(BaseModel):
    """Cancel only the named queued or active execution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cancel_request_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class DatabaseWorkerResponse(BaseModel):
    """Return one correlated result or a structured, redacted failure."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    request_id: str
    result: Any = None
    error: DatabaseWorkerErrorCode | None = None
    detail: str | None = None
