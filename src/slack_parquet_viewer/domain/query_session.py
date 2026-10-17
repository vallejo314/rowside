"""Validated requests and responses for a worker-local SQL result."""

from pydantic import BaseModel, ConfigDict, Field

from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest

RESULT_ID_PATTERN = r"^[0-9a-f]{32}$"


class QueryRunResult(BaseModel):
    """Return the result ID and first grid block created by Run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    result_id: str = Field(pattern=RESULT_ID_PATTERN)
    block: RowBlock


class SnapshotRowRequest(RowRequest):
    """Request a page from a stored result using the current grid state."""

    result_id: str = Field(pattern=RESULT_ID_PATTERN)


class SnapshotJsonPage(BaseModel):
    """Return formatted JSON row objects from one stored result page."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    records: tuple[str, ...]
    start_row: int = Field(ge=0)
    end_of_result: bool


class SnapshotValuesRequest(BaseModel):
    """Request string picker values from a stored result column."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    result_id: str = Field(pattern=RESULT_ID_PATTERN)
    column: str = Field(min_length=1)
