"""Validated row requests independent of a particular dataset."""

from pydantic import Field

from slack_parquet_viewer.domain.row_block import RowRange
from slack_parquet_viewer.domain.string_filter import StringFilter


class RowRequest(RowRange):
    """Request a bounded range with optional sort and string filters."""

    filters: dict[str, StringFilter] = Field(default_factory=dict)
