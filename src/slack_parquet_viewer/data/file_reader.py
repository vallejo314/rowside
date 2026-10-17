"""Open one authorized file through its explicit DuckDB reader."""

from pathlib import Path

import duckdb

from slack_parquet_viewer.domain.source_reader import CsvReader, FileReader, ParquetReader


def read_file_relation(
    path: Path, reader: FileReader, *, connection: duckdb.DuckDBPyConnection
) -> duckdb.DuckDBPyRelation:
    """Read the assigned file without inferring its format from its path.

    CSV uses commas, treats its first row as headers, and samples the full file
    (``sample_size=-1``). Conflicting column values fall back to ``VARCHAR``.

    Args:
        path: File already allowed by the restricted worker connection.
        reader: Validated reader chosen for the assigned file.
        connection: Worker-owned DuckDB connection.

    Returns:
        A lazy relation over the assigned file.
    """
    if isinstance(reader, ParquetReader):
        return connection.read_parquet(str(path))
    if isinstance(reader, CsvReader):
        return connection.read_csv(str(path), sep=",", header=True, skiprows=0, sample_size=-1)
    raise ValueError("Unsupported file format")
