"""Describe the validated reader selected for an authorized file."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from slack_parquet_viewer.domain.file_format import FileFormat


class ParquetReader(BaseModel):
    """Select the Parquet reader without format-specific options."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal[FileFormat.PARQUET] = FileFormat.PARQUET


class CsvReader(BaseModel):
    """Select the CSV reader without format-specific options."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal[FileFormat.CSV] = FileFormat.CSV


type FileReader = Annotated[ParquetReader | CsvReader, Field(discriminator="format")]


def file_reader_from_filename(filename: str) -> FileReader | None:
    """Choose a validated reader from a Slack file's final extension."""
    name = filename.casefold()
    if name.endswith(".parquet"):
        return ParquetReader()
    if name.endswith(".csv"):
        return CsvReader()
    return None
