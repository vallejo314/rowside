"""Query the fixed example result with DuckDB before fetching a row block."""

import duckdb

from slack_parquet_viewer.demo.grid_models import ExampleRowRange, ExampleSortColumn
from slack_parquet_viewer.demo.sample import example_inspection
from slack_parquet_viewer.domain.row_block import RowBlock

_SORT_COLUMNS: dict[ExampleSortColumn, str] = {
    "id": "data.id",
    "status": "data.status",
    "amount": "data.amount",
    "created_at": "data.created_at",
    "note": "data.note",
}


def fetch_example_rows(row_range: ExampleRowRange) -> RowBlock:
    """Sort typed example values in DuckDB, then fetch the requested block.

    Args:
        row_range: Bounded range and optional validated single-column sort.

    Returns:
        Display rows in their requested order and an end-of-result marker.
    """
    _, result = example_inspection()
    connection = duckdb.connect(":memory:")
    try:
        connection.execute(
            "CREATE TABLE data (id BIGINT, status VARCHAR, amount DECIMAL(10,2), created_at TIMESTAMP, note VARCHAR)"
        )
        connection.executemany("INSERT INTO data VALUES (?, ?, ?, ?, ?)", result.rows)
        order_column = _SORT_COLUMNS[row_range.sort_by or "id"]
        direction = (row_range.sort_direction or "asc").upper()
        rows = connection.execute(
            f"""SELECT id, status, CAST(amount AS VARCHAR), CAST(created_at AS VARCHAR), note
                FROM data
                ORDER BY {order_column} {direction} NULLS LAST, data.id ASC
                LIMIT ? OFFSET ?""",
            [row_range.end_row - row_range.start_row, row_range.start_row],
        ).fetchall()
    finally:
        connection.close()

    return RowBlock(
        columns=result.columns,
        rows=tuple(rows),
        start_row=row_range.start_row,
        end_of_result=row_range.end_row >= len(result.rows),
    )
