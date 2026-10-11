"""Validated row ranges and ordered blocks for the viewer API."""

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from slack_parquet_viewer.domain.query_result import QueryResult

MAX_BLOCK_ROWS = 200
MAX_BLOCK_RESPONSE_BYTES = 8 * 1024 * 1024  # 8 MiB of serialized row data.


class RowRange(BaseModel):
    """Validate a half-open row range before fetching a bounded block."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    start_row: int = Field(ge=0)
    end_row: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_size(self) -> Self:
        """Reject reversed, empty, or oversized ranges.

        Returns:
            The validated range.

        Raises:
            ValueError: If the range does not fit in one response block.
        """
        if not 0 < self.end_row - self.start_row <= MAX_BLOCK_ROWS:
            raise ValueError(f"Request between 1 and {MAX_BLOCK_ROWS} rows")
        return self


class RowBlock(QueryResult):
    """Return ordered columns and rows with a marker for the final block."""

    start_row: int = Field(ge=0)
    end_of_result: bool
