"""Query the generated example Parquet file with DuckDB."""

from pathlib import Path

import duckdb

from slack_parquet_viewer.demo.grid_models import ExampleRowRange, ExampleSortColumn
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.schema import Column

_SORT_COLUMNS: dict[ExampleSortColumn, str] = {
    "id": "data.id",
    "status": "data.status",
    "amount": "data.amount",
    "created_at": "data.created_at",
    "note": "data.note",
}


def fetch_example_rows(row_range: ExampleRowRange, fixture_path: Path) -> RowBlock:
    """Sort the complete Parquet result before fetching a bounded row block.

    Args:
        row_range: Bounded range and optional validated single-column sort.
        fixture_path: Trusted generated Parquet file to inspect.

    Returns:
        Ordered columns, display rows, and an end-of-result marker.
    """
    connection = duckdb.connect(":memory:")
    try:
        relation = connection.read_parquet(str(fixture_path))
        columns = tuple(
            Column(name=name, data_type=str(data_type))
            for name, data_type in zip(relation.columns, relation.types, strict=True)
        )
        block_size = row_range.end_row - row_range.start_row
        order_column = _SORT_COLUMNS[row_range.sort_by or "id"]
        direction = (row_range.sort_direction or "asc").upper()
        rows = connection.execute(
            f"""SELECT id, status, CAST(amount AS VARCHAR), CAST(created_at AS VARCHAR), note
                FROM read_parquet(?) AS data
                ORDER BY {order_column} {direction} NULLS LAST, data.id ASC
                LIMIT ? OFFSET ?""",
            [str(fixture_path), block_size + 1, row_range.start_row],
        ).fetchall()
    finally:
        connection.close()

    return RowBlock(
        columns=columns,
        rows=tuple(rows[:block_size]),
        start_row=row_range.start_row,
        end_of_result=len(rows) <= block_size,
    )
