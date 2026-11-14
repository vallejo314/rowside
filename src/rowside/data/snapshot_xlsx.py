"""Check snapshot content sizes in DuckDB before writing an Excel workbook."""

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
    """Reject oversized cell content before Python or the workbook buffers it."""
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
