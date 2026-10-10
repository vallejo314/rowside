"""Serve bounded row blocks from the generated example Parquet file."""

from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query

from slack_parquet_viewer.demo.fixture import DEFAULT_FIXTURE_PATH
from slack_parquet_viewer.demo.grid_models import ExampleRowRange
from slack_parquet_viewer.demo.grid_query import fetch_example_rows
from slack_parquet_viewer.domain.row_block import RowBlock


def create_app(fixture_path: Path = DEFAULT_FIXTURE_PATH) -> FastAPI:
    """Build an example API bound to one generated Parquet fixture.

    Args:
        fixture_path: Trusted local fixture path; never taken from a request.

    Returns:
        A FastAPI app that serves blocks from that fixture.
    """
    viewer_app = FastAPI(title="Slack Parquet Viewer example API")

    @viewer_app.get("/api/example/rows")
    def get_example_rows(row_range: Annotated[ExampleRowRange, Query()]) -> RowBlock:
        """Fetch a row block from generated data, without opening a Slack file.

        Args:
            row_range: Requested half-open range and optional sort.

        Returns:
            Rows in the requested range and whether the result is exhausted.

        Raises:
            HTTPException: If the local fixture has not been generated yet.
        """
        if not fixture_path.is_file():
            raise HTTPException(status_code=503, detail="Run 'pixi run -e dev fixture-parquet' to create example data")
        return fetch_example_rows(row_range, fixture_path)

    return viewer_app


app = create_app()
