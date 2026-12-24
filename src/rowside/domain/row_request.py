"""Sorted and filtered row-request models (`SortKey`, `RowRequest`) and sort-column validation."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rowside.domain.row_block import RowRange
from rowside.domain.string_filter import StringFilter

type SortDirection = Literal["asc", "desc"]
MAX_SORT_KEYS = 10


class SortKey(BaseModel):
    """Sort one output column in its priority order within a request."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    column: str = Field(min_length=1)
    direction: SortDirection


class SortableRowRange(RowRange):
    """Request a bounded range with ordered sort keys."""

    sorts: tuple[SortKey, ...] = Field(default=(), max_length=MAX_SORT_KEYS)

    @model_validator(mode="after")
    def validate_sorts(self) -> Self:
        """Reject duplicate sort columns via `validate_sort_columns`."""
        validate_sort_columns(self.sorts)
        return self


class RowRequest(SortableRowRange):
    """Request a bounded range with ordered sorts and string filters."""

    filters: dict[str, StringFilter] = Field(default_factory=dict)


def validate_sort_columns(sorts: tuple[SortKey, ...]) -> None:
    """Require each output column to appear at most once in the sort order."""
    columns = [sort.column for sort in sorts]
    if len(columns) != len(set(columns)):
        raise ValueError("Each sort column may appear only once")
