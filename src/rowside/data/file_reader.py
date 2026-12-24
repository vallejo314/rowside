"""Explicit DuckDB file-reader dispatcher (`read_file_relation`).

Opens an already authorized Parquet, CSV, or JSON file using the validated
`FileReader` choice instead of letting DuckDB infer formats from filenames.
"""

from pathlib import Path

import duckdb

from rowside.domain.source_reader import CsvReader, FileReader, JsonReader, ParquetReader


def read_file_relation(
    path: Path, reader: FileReader, *, connection: duckdb.DuckDBPyConnection
) -> duckdb.DuckDBPyRelation:
    """Return a lazy DuckDB relation for `path` using the explicit `reader` configuration.

    `path` must already be allowed by the restricted worker `connection`.
    `CsvReader` expects comma-separated values with a header on line 1 and
    samples the entire file (`sample_size=-1`) for type inference. `JsonReader`
    also samples the full file, uses `reader.layout` (`"auto"` or
    `"newline_delimited"`), rejects malformed records (`ignore_errors=False`),
    and forces uncompressed input rather than inferring compression from the
    filename.

    Raises:
        ValueError: If `reader` is not a direct DuckDB format (for example, `XlsxReader`).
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
