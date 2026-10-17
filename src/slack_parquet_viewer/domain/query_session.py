"""Validated requests and responses for a worker-local SQL result."""

from base64 import b64encode
from typing import Self

from pydantic import Base64Bytes, BaseModel, ConfigDict, Field, model_validator

from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.string_filter import StringFilter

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


class SnapshotExportRequest(BaseModel):
    """Export a stored result in the grid's current order and filter state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    result_id: str = Field(pattern=RESULT_ID_PATTERN)
    sorts: tuple[SortKey, ...] = Field(default=(), max_length=10)
    filters: dict[str, StringFilter] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_sorts(self) -> Self:
        """Reject duplicate sort columns before building the export query."""
        columns = [sort.column for sort in self.sorts]
        if len(columns) != len(set(columns)):
            raise ValueError("Each sort column may appear only once")
        return self


class SnapshotExportResult(BaseModel):
    """Carry export bytes as base64 over the JSON worker protocol."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    content: Base64Bytes = Field(repr=False)

    @classmethod
    def from_bytes(cls, content: bytes) -> Self:
        """Encode raw file bytes for the validated JSON transport field."""
        return cls(content=b64encode(content))


class SnapshotValuesRequest(BaseModel):
    """Request string picker values from a stored result column."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    result_id: str = Field(pattern=RESULT_ID_PATTERN)
    column: str = Field(min_length=1)
