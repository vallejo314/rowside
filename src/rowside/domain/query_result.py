"""Bounded, ordered rows returned by an internal preview or user SQL query."""

from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from rowside.domain.schema import Column

MAX_SAFE_JSON_INTEGER = (1 << 53) - 1  # Maximum safe integer for JavaScript Number.

type CellValue = str | int | float | bool | None


class QueryResult(BaseModel):
    """Carry bounded rows from an internal preview or a later user query.

    Attributes:
        columns: Ordered output columns, which may differ from the file schema.
        rows: Returned rows only; their count does not imply total matching rows.
    """

    model_config = ConfigDict(frozen=True)

    columns: tuple[Column, ...]
    rows: tuple[tuple[CellValue, ...], ...]

    @model_validator(mode="after")
    def validate_rows(self) -> Self:
        """Reject rows whose width differs from the output schema.

        Returns:
            The validated result.

        Raises:
            ValueError: If any row has the wrong number of cells.
        """
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("Every query result row must match the output columns")
        return self
