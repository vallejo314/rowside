"""Define the typed request protocol for a Parquet worker."""

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from slack_parquet_viewer.domain.query_request import QueryRowRequest, QueryValuesRequest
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


class WorkerQueryRowsRequest(BaseModel):
    """Ask the worker for a bounded block from one SQL SELECT."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["query_rows"] = "query_rows"
    request: QueryRowRequest


class WorkerQueryValuesRequest(BaseModel):
    """Ask the worker for choices in one SQL result column."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["query_values"] = "query_values"
    request: QueryValuesRequest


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
    WorkerRowsRequest | WorkerQueryRowsRequest | WorkerQueryValuesRequest | WorkerSchemaRequest | WorkerValuesRequest,
    Field(discriminator="kind"),
]


class WorkerErrorResponse(BaseModel):
    """Report a recoverable worker request failure."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["error"] = "error"
    code: Literal["response_too_large", "invalid_column", "invalid_sql"]
    detail: str | None = None
