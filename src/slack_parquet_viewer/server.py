"""Serve bounded row blocks from the fixed example result."""

from typing import Annotated

from fastapi import FastAPI, Query

from slack_parquet_viewer.demo.sample import example_inspection
from slack_parquet_viewer.domain.row_block import RowBlock, RowRange

app = FastAPI(title="Slack Parquet Viewer example API")


@app.get("/api/example/rows")
def get_example_rows(row_range: Annotated[RowRange, Query()]) -> RowBlock:
    """Fetch a row block from generated data, without opening a Slack file.

    Args:
        row_range: Requested half-open range, with a bounded block size.

    Returns:
        Rows in the requested range and whether the result is exhausted.
    """
    _, result = example_inspection()
    return RowBlock(
        columns=result.columns,
        rows=result.rows[row_range.start_row : row_range.end_row],
        start_row=row_range.start_row,
        end_of_result=row_range.end_row >= len(result.rows),
    )
