"""Convert DuckDB result columns and cells into bounded grid values."""

import math
from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

import duckdb

from slack_parquet_viewer.domain.query_result import CellValue
from slack_parquet_viewer.domain.row_block import MAX_BLOCK_RESPONSE_BYTES
from slack_parquet_viewer.domain.schema import Column

MAX_DISPLAY_COLUMNS = 1024
MAX_DISPLAY_CHARACTERS = 1024
MAX_SAFE_JSON_INTEGER = (1 << 53) - 1  # Largest integer JavaScript Number can represent exactly.
_NATIVE_SCALAR_TYPES = frozenset(
    {
        "BOOLEAN",
        "TINYINT",
        "SMALLINT",
        "INTEGER",
        "BIGINT",
        "HUGEINT",
        "UTINYINT",
        "USMALLINT",
        "UINTEGER",
        "UBIGINT",
        "UHUGEINT",
        "FLOAT",
        "DOUBLE",
        "DATE",
        "UUID",
    }
)


class RowBlockTooLargeError(ValueError):
    """Report a schema too wide to materialize as one bounded row block."""


def columns_for_relation(relation: duckdb.DuckDBPyRelation) -> tuple[Column, ...]:
    """Pair relation column names and types in order."""
    return tuple(
        Column(name=name, data_type=str(data_type))
        for name, data_type in zip(relation.columns, relation.types, strict=True)
    )


def column_sql(name: str, *, alias: str | None = "data") -> str:
    """Quote a column name that has already been checked against the schema."""
    prefix = f"{alias}." if alias is not None else ""
    return f"{prefix}{quoted_identifier(name)}"


def quoted_identifier(name: str) -> str:
    """Escape one DuckDB identifier without changing its spelling."""
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def display_char_limit(block_size: int, column_count: int) -> int:
    """Reserve room for JSON escaping across the requested block."""
    # Allow eight serialized bytes per character, including escaping and row separators.
    return min(MAX_DISPLAY_CHARACTERS, max(1, MAX_BLOCK_RESPONSE_BYTES // (8 * block_size * max(1, column_count))))


def display_column_sql(column: Column, character_limit: int, *, alias: str | None = "data") -> str:
    """Bound variable-width cells before DuckDB passes them to Python."""
    reference = column_sql(column.name, alias=alias)
    if column.data_type == "BLOB":
        value_sql = f"'[binary: ' || octet_length({reference})::VARCHAR || ' bytes]'"
    elif column.data_type in _NATIVE_SCALAR_TYPES or column.data_type.startswith(("DECIMAL(", "TIMESTAMP", "TIME")):
        value_sql = reference
    else:
        text_sql = f"CAST({reference} AS VARCHAR)"
        value_sql = (
            f"CASE WHEN length({text_sql}) > {character_limit} "
            f"THEN left({text_sql}, {character_limit}) || '…' ELSE {text_sql} END"
        )
    return f"{value_sql} AS {quoted_identifier(column.name)}"


def display_value(value: object) -> CellValue:
    """Format typed cells only after DuckDB has filtered, sorted, and sliced them."""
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
