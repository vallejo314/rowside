"""Define the trusted source assigned to a row worker."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class RowWorkerSource(BaseModel):
    """Bind a worker session to one caller-trusted Parquet file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: Path
    tie_break_column: str = Field(min_length=1)
