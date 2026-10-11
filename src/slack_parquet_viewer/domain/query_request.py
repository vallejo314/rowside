"""Validated SQL row requests for a bounded preview."""

from pydantic import BaseModel, ConfigDict, Field

from slack_parquet_viewer.domain.row_request import RowRequest

MAX_SQL_CHARACTERS = 32_768


class QueryRowRequest(RowRequest):
    """Read a bounded SQL result range with optional outer sorts and filters."""

    sql: str = Field(min_length=1, max_length=MAX_SQL_CHARACTERS)


class QueryValuesRequest(BaseModel):
    """List choices from a string column in one SQL result."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sql: str = Field(min_length=1, max_length=MAX_SQL_CHARACTERS)
    column: str = Field(min_length=1)
