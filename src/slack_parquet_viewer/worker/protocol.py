"""Define the typed request protocol for a file worker."""

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from slack_parquet_viewer.domain.export import ExportFormat
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.query_session import SnapshotExportRequest, SnapshotRowRequest, SnapshotValuesRequest
from slack_parquet_viewer.domain.row_block import MAX_BLOCK_RESPONSE_BYTES
from slack_parquet_viewer.domain.source_reader import FileReader
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.domain.worker_limits import WorkerLimits

MAX_RESPONSE_BYTES = MAX_BLOCK_RESPONSE_BYTES


class WorkerSource(BaseModel):
    """Bind a worker session to one caller-trusted file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: Path
    reader: FileReader


class WorkerStart(BaseModel):
    """Assign one data source and scratch directory to the child."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: WorkerSource
    scratch_directory: Path
    export_directory: Path
    limits: WorkerLimits


class WorkerSchemaRequest(BaseModel):
    """Ask the assigned worker for its source schema."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["schema"] = "schema"


class WorkerQueryRunRequest(BaseModel):
    """Materialize one SQL SELECT and return its first row block."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["query_run"] = "query_run"
    request: QueryRowRequest


class WorkerSnapshotRowsRequest(BaseModel):
    """Ask the worker for a block from a stored SQL result."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["snapshot_rows"] = "snapshot_rows"
    request: SnapshotRowRequest


class WorkerSnapshotJsonRequest(BaseModel):
    """Ask the worker for formatted rows from a stored SQL result."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["snapshot_json"] = "snapshot_json"
    request: SnapshotRowRequest


class WorkerSnapshotExportRequest(BaseModel):
    """Ask the worker for a complete export in the selected format."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["snapshot_export"] = "snapshot_export"
    format: ExportFormat
    request: SnapshotExportRequest


class WorkerSnapshotValuesRequest(BaseModel):
    """Ask the worker for choices in one stored SQL result column."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["snapshot_values"] = "snapshot_values"
    request: SnapshotValuesRequest


class WorkerValuesResponse(BaseModel):
    """Carry complete choices or a text-filter fallback signal."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    result: ValueOptionsResult


type WorkerRequest = Annotated[
    WorkerQueryRunRequest
    | WorkerSnapshotRowsRequest
    | WorkerSnapshotJsonRequest
    | WorkerSnapshotExportRequest
    | WorkerSnapshotValuesRequest
    | WorkerSchemaRequest,
    Field(discriminator="kind"),
]


class WorkerErrorResponse(BaseModel):
    """Report a recoverable worker request failure."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["error"] = "error"
    code: Literal[
        "response_too_large", "result_too_large", "unknown_result", "invalid_sql", "invalid_source", "invalid_export"
    ]
    detail: str | None = None
