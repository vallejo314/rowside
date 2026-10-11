"""Query the generated example Parquet file with DuckDB."""

from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path

import duckdb

from slack_parquet_viewer.domain.query_result import CellValue
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.schema import Column
from slack_parquet_viewer.domain.string_filter import StringFilter, TextFilter


class InvalidColumnError(ValueError):
    """Report a requested column absent from or incompatible with the result."""


def fetch_example_rows(request: RowRequest, fixture_path: Path) -> RowBlock:
    """Filter and sort the complete Parquet result before fetching a block.

    Args:
        request: Dataset-independent range, sort, and string filters.
        fixture_path: Trusted generated Parquet file to inspect.

    Returns:
        Ordered columns, display rows, and an end-of-result marker.

    Raises:
        InvalidColumnError: If a requested column cannot be used with the file.
    """
    connection = duckdb.connect(":memory:")
    try:
        relation = connection.read_parquet(str(fixture_path))
        columns = tuple(
            Column(name=name, data_type=str(data_type))
            for name, data_type in zip(relation.columns, relation.types, strict=True)
        )
        column_types = {column.name: column.data_type for column in columns}
        if "id" not in column_types:
            raise InvalidColumnError("The example result requires an id column for stable row order")
        block_size = request.end_row - request.start_row
        order_sql = _order_sql(request.sorts, column_types)
        where_sql, filter_parameters = _filter_sql(request.filters, column_types)
        rows = connection.execute(
            f"""SELECT *
                FROM read_parquet(?) AS data
                WHERE {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?""",
            [str(fixture_path), *filter_parameters, block_size + 1, request.start_row],
        ).fetchall()
    finally:
        connection.close()

    return RowBlock(
        columns=columns,
        rows=tuple(tuple(_display_value(value) for value in row) for row in rows[:block_size]),
        start_row=request.start_row,
        end_of_result=len(rows) <= block_size,
    )


def _order_sql(sorts: tuple[SortKey, ...], column_types: dict[str, str]) -> str:
    """Preserve sort priority and add a stable ID tie breaker when needed.

    Args:
        sorts: Validated sort choices in their requested order.
        column_types: Types from the opened result schema.

    Returns:
        Safe SQL order expressions for the complete result.

    Raises:
        InvalidColumnError: If a sort column is absent from the result.
    """
    expressions: list[str] = []
    for sort in sorts:
        if sort.column not in column_types:
            raise InvalidColumnError(f"Unknown sort column: {sort.column}")
        expressions.append(f"{_column_sql(sort.column)} {sort.direction.upper()} NULLS LAST")
    if not any(sort.column == "id" for sort in sorts):
        expressions.append(f"{_column_sql('id')} ASC")
    return ", ".join(expressions)


def _filter_sql(filters: dict[str, StringFilter], column_types: dict[str, str]) -> tuple[str, list[object]]:
    """Build predicates from validated columns while binding every filter value.

    Args:
        filters: Active text or selected-value filters keyed by column name.
        column_types: Types from the opened result schema.

    Returns:
        The combined SQL predicate and its positional parameter values.
    """
    predicates: list[str] = []
    parameters: list[object] = []
    for column, model in filters.items():
        if column_types.get(column) != "VARCHAR":
            raise InvalidColumnError(f"Unknown or non-string filter column: {column}")
        expression = _column_sql(column)
        if isinstance(model, TextFilter):
            predicate = (
                f"contains(lower({expression}), lower(?))"
                if model.operator == "contains"
                else f"lower({expression}) = lower(?)"
            )
            predicates.append(predicate)
            parameters.append(model.value)
            continue

        selected = [value for value in model.values if value is not None]
        choices: list[str] = []
        if selected:
            placeholders = ", ".join("?" for _ in selected)
            choices.append(f"{expression} IN ({placeholders})")
            parameters.extend(selected)
        if None in model.values:
            choices.append(f"{expression} IS NULL")
        predicates.append(f"({' OR '.join(choices)})" if choices else "FALSE")
    return " AND ".join(predicates) if predicates else "TRUE", parameters


def _column_sql(name: str) -> str:
    """Quote a column name that has already been checked against the schema."""
    escaped = name.replace('"', '""')
    return f'data."{escaped}"'


def _display_value(value: object) -> CellValue:
    """Format typed cells only after DuckDB has filtered, sorted, and sliced them."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    raise TypeError(f"Unsupported example cell type: {type(value).__name__}")
