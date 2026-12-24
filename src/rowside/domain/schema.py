"""Ordered column schema models (`Column`, `ResultSchema`) shared by files and query results."""

from pydantic import BaseModel, ConfigDict, Field


class Column(BaseModel):
    """Describe one column in an ordered file schema or query result.

    Its position comes from the containing sequence, so duplicate names do not
    collapse distinct columns.
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1)
    data_type: str = Field(min_length=1)


class ResultSchema(BaseModel):
    """Carry output columns in their result order."""

    model_config = ConfigDict(frozen=True)

    columns: tuple[Column, ...]
