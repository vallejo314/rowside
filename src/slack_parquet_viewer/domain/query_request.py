"""Validated SQL row requests for a bounded preview."""

from pydantic import Field

from slack_parquet_viewer.domain.row_request import RowRequest

MAX_SQL_CHARACTERS = 32_768


class QueryRowRequest(RowRequest):
    """Read a bounded SQL result range with optional outer sorts and filters."""

    sql: str = Field(min_length=1, max_length=MAX_SQL_CHARACTERS)
