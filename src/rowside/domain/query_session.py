"""Worker-local SQL snapshot request and response models (`RESULT_ID_PATTERN` and session payloads).

Defines validated run, apply, paging, JSON-page, base64 export, and
value-picker schemas shared across the API and worker transports.
"""

from base64 import b64encode
from typing import Self

from pydantic import Base64Bytes, BaseModel, ConfigDict, Field, model_validator

from rowside.domain.query_request import MAX_SQL_CHARACTERS
from rowside.domain.row_block import RowBlock
from rowside.domain.row_request import MAX_SORT_KEYS, RowRequest, SortKey, validate_sort_columns
from rowside.domain.string_filter import StringFilter
from rowside.domain.workbook import WorkbookDataset, WorkbookSelection

RESULT_ID_PATTERN = r"^[0-9a-f]{32}$"


class QueryRunResult(BaseModel):
    """Return the result ID and first grid block created by Run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    result_id: str = Field(pattern=RESULT_ID_PATTERN)
    block: RowBlock


class QueryApplyRequest(RowRequest):
    """Import a durable selection and execute SQL in one worker operation."""

    sql: str = Field(min_length=1, max_length=MAX_SQL_CHARACTERS, pattern=r"\S")
    workbook: WorkbookSelection | None = None


class QueryApplyResult(QueryRunResult):
    """Return a filtered first page and its selected workbook handle."""

    dataset: WorkbookDataset | None = None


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
    sorts: tuple[SortKey, ...] = Field(default=(), max_length=MAX_SORT_KEYS)
    filters: dict[str, StringFilter] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_sorts(self) -> Self:
        """Reject duplicate sort columns before building the export query."""
        validate_sort_columns(self.sorts)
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
