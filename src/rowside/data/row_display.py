"""DuckDB result-schema extraction and bounded grid cell formatting helpers.

Contains `columns_for_relation`, `display_char_limit`, `display_column_sql`,
`display_value`, and the preview caps (`MAX_DISPLAY_COLUMNS`,
`MAX_DISPLAY_CHARACTERS`). Bounds variable-width cells inside DuckDB before
fetching rows into Python, then normalizes Python values into JSON-safe grid
`CellValue`s.
"""

import math
from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

import duckdb

from rowside.data.sql_identifiers import column_sql as column_sql
from rowside.data.sql_identifiers import quoted_identifier as quoted_identifier
from rowside.data.sql_types import is_numeric_type
from rowside.domain.query_errors import RowBlockTooLargeError as RowBlockTooLargeError
from rowside.domain.query_result import MAX_SAFE_JSON_INTEGER as MAX_SAFE_JSON_INTEGER
from rowside.domain.query_result import CellValue
from rowside.domain.row_block import MAX_BLOCK_RESPONSE_BYTES
from rowside.domain.schema import Column

MAX_DISPLAY_COLUMNS = 1024
MAX_DISPLAY_CHARACTERS = 1024


def columns_for_relation(relation: duckdb.DuckDBPyRelation) -> tuple[Column, ...]:
    """Return ordered `Column` metadata pairing `relation.columns` with stringified DuckDB types."""
    return tuple(
        Column(name=name, data_type=str(data_type))
        for name, data_type in zip(relation.columns, relation.types, strict=True)
    )


def display_char_limit(block_size: int, column_count: int) -> int:
    """Calculate the per-cell character cap for a block of `block_size` by `column_count` cells.

    Reserves 8 serialized bytes per character within `MAX_BLOCK_RESPONSE_BYTES`
    for JSON escaping and separators, clamped to `[1, MAX_DISPLAY_CHARACTERS]`.
    `block_size` must be positive; zero `column_count` is treated as 1.
    """
    # Allow eight serialized bytes per character, including escaping and row separators.
    return min(MAX_DISPLAY_CHARACTERS, max(1, MAX_BLOCK_RESPONSE_BYTES // (8 * block_size * max(1, column_count))))


def display_column_sql(column: Column, character_limit: int, *, alias: str | None = "data") -> str:
    """Build a SELECT projection expression that bounds variable-width cells in DuckDB.

    `BLOB` columns render as `"[binary: <n> bytes]"` (preserving `NULL`),
    `BOOLEAN`, `UUID`, and scalar numeric types pass through uncast, and all
    other types cast to `VARCHAR` and truncate to `character_limit` characters
    plus a trailing `…` when longer. `column.name` must already be validated
    against the schema; `alias` is inserted unquoted and must be a trusted
    internal SQL alias (or `None` for an unqualified column).
    """
    reference = column_sql(column.name, alias=alias)
    if column.data_type == "BLOB":
        value_sql = f"'[binary: ' || octet_length({reference})::VARCHAR || ' bytes]'"
    elif column.data_type in {"BOOLEAN", "UUID"} or is_numeric_type(column.data_type):
        value_sql = reference
    else:
        text_sql = f"CAST({reference} AS VARCHAR)"
        value_sql = (
            f"CASE WHEN length({text_sql}) > {character_limit} "
            f"THEN left({text_sql}, {character_limit}) || '…' ELSE {text_sql} END"
        )
    return f"{value_sql} AS {quoted_identifier(column.name)}"


def display_value(value: object) -> CellValue:
    """Convert one fetched cell value into a JSON-safe grid `CellValue`.

    Call only after DuckDB has filtered, sorted, and sliced the page. Stringifies
    integers outside JavaScript's safe range (`MAX_SAFE_JSON_INTEGER`),
    non-finite floats (`"NaN"`, `"Infinity"`, `"-Infinity"`), `UUID`, `Decimal`,
    and `date`, `time`, and `datetime` values (`isoformat()`, with a space
    separator for `datetime`), and replaces `bytes` with `"[binary: <n> bytes]"`.
    Raises `TypeError` for unsupported Python types (including `timedelta`).
    """
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int):
        return str(value) if abs(value) > MAX_SAFE_JSON_INTEGER else value
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return value
    if isinstance(value, bytes):
        return f"[binary: {len(value)} bytes]"
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    raise TypeError(f"Unsupported cell type: {type(value).__name__}")
