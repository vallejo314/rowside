"""Open one authorized file through its explicit DuckDB reader."""

from pathlib import Path

import duckdb

from slack_parquet_viewer.domain.source_reader import CsvReader, FileReader, JsonReader, ParquetReader


def read_file_relation(
    path: Path, reader: FileReader, *, connection: duckdb.DuckDBPyConnection
) -> duckdb.DuckDBPyRelation:
    """Read the assigned file without inferring its format from its path.

    CSV uses commas and a header row. CSV and JSON sample the full file for
    types; JSON Lines requires one complete value per line.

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
    if isinstance(reader, JsonReader):
        # DuckDB 1.5 accepts "uncompressed" here, but its Python stub lists "none" instead.
        return connection.read_json(
            str(path),
            format=reader.layout,
            sample_size=-1,
            ignore_errors=False,
            compression="uncompressed",  # type: ignore[arg-type]
        )
    raise ValueError("Unsupported file format")
