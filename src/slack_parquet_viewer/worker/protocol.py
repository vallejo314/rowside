"""Define the typed request protocol for a Parquet worker."""

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.query_session import SnapshotRowRequest, SnapshotValuesRequest
from slack_parquet_viewer.domain.row_block import MAX_BLOCK_RESPONSE_BYTES
from slack_parquet_viewer.domain.row_request import RowRequest
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult

MAX_RESPONSE_BYTES = MAX_BLOCK_RESPONSE_BYTES


class RowWorkerSource(BaseModel):
    """Bind a worker session to one caller-trusted Parquet file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: Path
    tie_break_column: str = Field(min_length=1)


class RowWorkerStart(BaseModel):
    """Assign one data source and scratch directory to the child."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: RowWorkerSource
    scratch_directory: Path


class WorkerRowsRequest(BaseModel):
    """Ask the assigned worker for one bounded row block."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["rows"] = "rows"
    request: RowRequest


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


class WorkerSnapshotValuesRequest(BaseModel):
    """Ask the worker for choices in one stored SQL result column."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["snapshot_values"] = "snapshot_values"
    request: SnapshotValuesRequest


class WorkerValuesRequest(BaseModel):
    """Ask the assigned worker for choices in one string column."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["values"] = "values"
    column: str = Field(min_length=1)


class WorkerValuesResponse(BaseModel):
    """Carry complete choices or a text-filter fallback signal."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    result: ValueOptionsResult


type WorkerRequest = Annotated[
    WorkerRowsRequest
    | WorkerQueryRunRequest
    | WorkerSnapshotRowsRequest
    | WorkerSnapshotValuesRequest
    | WorkerSchemaRequest
    | WorkerValuesRequest,
    Field(discriminator="kind"),
]


class WorkerErrorResponse(BaseModel):
    """Report a recoverable worker request failure."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["error"] = "error"
    code: Literal["response_too_large", "result_too_large", "unknown_result", "invalid_column", "invalid_sql"]
    detail: str | None = None
