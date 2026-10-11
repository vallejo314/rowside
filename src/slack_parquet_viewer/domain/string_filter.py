"""Validated string filters shared by grid query requests."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class TextFilter(BaseModel):
    """Match non-null text by a case-insensitive condition."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["text"]
    operator: Literal["contains", "equals"]
    value: str = Field(min_length=1)


class ValuesFilter(BaseModel):
    """Keep selected string values, including an optional null choice."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["values"]
    values: tuple[str | None, ...] = Field(max_length=25)


type StringFilter = Annotated[TextFilter | ValuesFilter, Field(discriminator="kind")]
