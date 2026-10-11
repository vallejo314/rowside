"""Define the trusted source assigned to a row worker."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from slack_parquet_viewer.domain.row_block import MAX_BLOCK_RESPONSE_BYTES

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


class WorkerErrorResponse(BaseModel):
    """Report a recoverable row-request failure."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["error"] = "error"
    code: Literal["response_too_large", "invalid_column"]
