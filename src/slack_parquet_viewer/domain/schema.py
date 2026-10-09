"""Ordered column metadata shared by file schemas and query results."""

from pydantic import BaseModel, ConfigDict, Field


class Column(BaseModel):
    """Describe one column in an ordered file schema or query result.

    Its position comes from the containing sequence, so duplicate names do not
    collapse distinct columns.
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1)
    data_type: str = Field(min_length=1)
