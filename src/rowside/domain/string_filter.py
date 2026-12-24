"""Grid string-filter models (`StringFilter`) and value-picker responses (`ValueOptionsResult`)."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_DISTINCT_VALUES = 25
MAX_PICKER_VALUE_CHARACTERS = 256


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
    values: tuple[str | None, ...] = Field(max_length=MAX_DISTINCT_VALUES)


type StringFilter = Annotated[TextFilter | ValuesFilter, Field(discriminator="kind")]


class ValueChoices(BaseModel):
    """List distinct string choices, including null, when they fit within the picker cap."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["values"] = "values"
    values: tuple[str | None, ...] = Field(max_length=MAX_DISTINCT_VALUES)


class TooManyValues(BaseModel):
    """Tell the picker to use text search when distinct choices exceed the cap."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["too_many"] = "too_many"


class ValuesTooLong(BaseModel):
    """Tell the picker to use text search when a value cannot be listed in full."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["too_long"] = "too_long"


type ValueOptionsResult = Annotated[ValueChoices | TooManyValues | ValuesTooLong, Field(discriminator="kind")]
