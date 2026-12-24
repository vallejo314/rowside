"""Initial SQL run request model (`QueryRowRequest`) and query-length cap (`MAX_SQL_CHARACTERS`)."""

from pydantic import Field

from rowside.domain.row_request import RowRequest
from rowside.domain.workbook import DATASET_ID_PATTERN

MAX_SQL_CHARACTERS = 32_768


class QueryRowRequest(RowRequest):
    """Read a bounded SQL result range with optional outer sorts and filters."""

    sql: str = Field(min_length=1, max_length=MAX_SQL_CHARACTERS)
    dataset_id: str | None = Field(default=None, pattern=DATASET_ID_PATTERN)
