"""Define the trusted source assigned to a row worker."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_RESPONSE_BYTES = 8 * 1024 * 1024  # 8 MiB of serialized row data.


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
    """Report a row block that exceeds the worker response limit."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["error"] = "error"
    code: Literal["response_too_large"] = "response_too_large"
