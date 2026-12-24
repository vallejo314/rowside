"""Supported source file format enum (`FileFormat`) for file workers."""

from enum import StrEnum


class FileFormat(StrEnum):
    """Select source handling for an authorized file."""

    PARQUET = "parquet"
    CSV = "csv"
    JSON = "json"
    XLSX = "xlsx"
