"""Define the job sent to the row worker."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from slack_parquet_viewer.domain.row_request import RowRequest


class RowWorkerJob(BaseModel):
    """Describe one caller-trusted Parquet source and a validated row request."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: Path
    request: RowRequest
    tie_break_column: str = Field(min_length=1)
