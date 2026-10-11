"""Validated SQL row requests for a bounded preview."""

from pydantic import Field

from slack_parquet_viewer.domain.row_block import RowRange


class QueryRowRequest(RowRange):
    """Read a row range from one SQL SELECT over the current source."""

    sql: str = Field(min_length=1, max_length=32_768)
