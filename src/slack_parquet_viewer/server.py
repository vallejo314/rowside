"""Serve bounded row blocks from the fixed example result."""

from typing import Annotated

from fastapi import FastAPI, Query

from slack_parquet_viewer.demo.grid_models import ExampleRowRange
from slack_parquet_viewer.demo.grid_query import fetch_example_rows
from slack_parquet_viewer.domain.row_block import RowBlock

app = FastAPI(title="Slack Parquet Viewer example API")


@app.get("/api/example/rows")
def get_example_rows(row_range: Annotated[ExampleRowRange, Query()]) -> RowBlock:
    """Fetch a row block from generated data, without opening a Slack file.

    Args:
        row_range: Requested half-open range, with a bounded block size.

    Returns:
        Rows in the requested range and whether the result is exhausted.
    """
    return fetch_example_rows(row_range)
