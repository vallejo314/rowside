"""Name the file formats accepted by a query worker."""

from enum import StrEnum


class FileFormat(StrEnum):
    """Select the DuckDB reader for an authorized file."""

    PARQUET = "parquet"
    CSV = "csv"
    JSON = "json"
