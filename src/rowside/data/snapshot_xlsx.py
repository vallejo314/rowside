"""Pre-export DuckDB size validator (`validate_xlsx_size`) for Excel exports.

Checks cell count, single-cell character length, and aggregate UTF-8 byte
budget directly in DuckDB before Python streams rows into `write_xlsx`.
"""

import duckdb

from rowside.data.sql_identifiers import column_sql
from rowside.domain.excel_export import (
    MAX_EXCEL_CELL_CHARACTERS,
    MAX_EXCEL_CELLS,
    MAX_EXCEL_CONTENT_BYTES,
    ExcelExportError,
    ExcelExportReason,
)
from rowside.domain.schema import Column


def validate_xlsx_size(
    query: str,
    parameters: list[object],
    columns: tuple[Column, ...],
    *,
    connection: duckdb.DuckDBPyConnection,
) -> None:
    """Reject results exceeding Excel export limits inside DuckDB before buffering rows.

    Expects non-empty `columns`. Casts each column of `query` to `VARCHAR` and
    checks:
    - `(row_count + 1) * len(columns) <= MAX_EXCEL_CELLS` (`CELL_COUNT`)
    - longest cell character length `<= MAX_EXCEL_CELL_CHARACTERS` (`CELL_LENGTH`)
    - sum of UTF-8 cell and header bytes `<= MAX_EXCEL_CONTENT_BYTES` (`CONTENT_SIZE`)

    `write_xlsx` separately enforces UTF-16 code-unit lengths, header rules,
    and worksheet dimensions. Raises `ExcelExportError` with the matching
    `ExcelExportReason` when any limit is exceeded.
    """
    text = [f"CAST({column_sql(column.name, alias='checked')} AS VARCHAR)" for column in columns]
    byte_lengths = ", ".join(f"octet_length(encode({expression}))" for expression in text)
    character_lengths = ", ".join(f"length({expression})" for expression in text)
    size = connection.execute(
        f"SELECT count(*), coalesce(sum(list_sum([{byte_lengths}])), 0), "
        f"coalesce(max(list_max([{character_lengths}])), 0) FROM ({query}) AS checked",
        parameters,
    ).fetchone()
    assert size is not None
    if (size[0] + 1) * len(columns) > MAX_EXCEL_CELLS:
        raise ExcelExportError(ExcelExportReason.CELL_COUNT)
    if size[2] > MAX_EXCEL_CELL_CHARACTERS:
        raise ExcelExportError(ExcelExportReason.CELL_LENGTH)
    header_bytes = sum(len(column.name.encode("utf-8")) for column in columns)
    if size[1] + header_bytes > MAX_EXCEL_CONTENT_BYTES:
        raise ExcelExportError(ExcelExportReason.CONTENT_SIZE)
