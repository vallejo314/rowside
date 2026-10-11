"""Validated row requests independent of a particular dataset."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from slack_parquet_viewer.domain.row_block import RowRange
from slack_parquet_viewer.domain.string_filter import StringFilter

type SortDirection = Literal["asc", "desc"]


class SortKey(BaseModel):
    """Sort one output column in its priority order within a request."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    column: str = Field(min_length=1)
    direction: SortDirection


class SortableRowRange(RowRange):
    """Request a bounded range with ordered sort keys."""

    sorts: tuple[SortKey, ...] = Field(default=(), max_length=10)

    @model_validator(mode="after")
    def validate_sorts(self) -> Self:
        """Reject repeated sort columns that would give ambiguous priorities.

        Returns:
            The validated request.

        Raises:
            ValueError: If a column is sorted more than once.
        """
        columns = [sort.column for sort in self.sorts]
        if len(columns) != len(set(columns)):
            raise ValueError("Each sort column may appear only once")
        return self


class RowRequest(SortableRowRange):
    """Request a bounded range with ordered sorts and string filters."""

    filters: dict[str, StringFilter] = Field(default_factory=dict)
