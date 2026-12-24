"""Discriminated source-reader models (`FileReader`) and filename extension resolver."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from rowside.domain.file_format import FileFormat


class ParquetReader(BaseModel):
    """Select the Parquet reader without format-specific options."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal[FileFormat.PARQUET] = FileFormat.PARQUET


class CsvReader(BaseModel):
    """Select the CSV reader without format-specific options."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal[FileFormat.CSV] = FileFormat.CSV


class JsonReader(BaseModel):
    """Read JSON records using the layout selected from the file extension."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal[FileFormat.JSON] = FileFormat.JSON
    layout: Literal["auto", "newline_delimited"] = "auto"


class XlsxReader(BaseModel):
    """Discover a workbook before choosing the dataset to query."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal[FileFormat.XLSX] = FileFormat.XLSX


type FileReader = Annotated[ParquetReader | CsvReader | JsonReader | XlsxReader, Field(discriminator="format")]


def file_reader_from_filename(filename: str) -> FileReader | None:
    """Select a `FileReader` case-insensitively from `filename`'s final extension, or `None` if unsupported.

    Maps `.parquet` to `ParquetReader`, `.csv` to `CsvReader`, `.jsonl`/`.ndjson`
    to `JsonReader(layout="newline_delimited")`, `.json` to `JsonReader()`, and
    `.xlsx` to `XlsxReader`.
    """
    name = filename.casefold()
    if name.endswith(".parquet"):
        return ParquetReader()
    if name.endswith(".csv"):
        return CsvReader()
    if name.endswith((".jsonl", ".ndjson")):
        return JsonReader(layout="newline_delimited")
    if name.endswith(".json"):
        return JsonReader()
    if name.endswith(".xlsx"):
        return XlsxReader()
    return None
