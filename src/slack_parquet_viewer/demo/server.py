"""Serve bounded row blocks from the generated example Parquet file."""

from pathlib import Path

from fastapi import FastAPI, HTTPException

from slack_parquet_viewer.data.parquet_query import (
    InvalidColumnError,
    fetch_parquet_rows,
    fetch_parquet_schema,
    fetch_parquet_values,
)
from slack_parquet_viewer.demo.fixture import DEFAULT_FIXTURE_PATH
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest
from slack_parquet_viewer.domain.schema import ResultSchema
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult


def create_app(fixture_path: Path = DEFAULT_FIXTURE_PATH) -> FastAPI:
    """Build an example API bound to one generated Parquet fixture.

    Args:
        fixture_path: Trusted local fixture path; never taken from a request.

    Returns:
        A FastAPI app that serves blocks from that fixture.
    """
    viewer_app = FastAPI(title="Slack Parquet Viewer example API")

    @viewer_app.post("/api/example/rows")
    def query_example_rows(request: RowRequest) -> RowBlock:
        """Fetch a filtered row block from generated Parquet data.

        Args:
            request: Requested half-open range, sort, and column filters.

        Returns:
            Rows in the requested range and whether the result is exhausted.

        Raises:
            HTTPException: If the fixture is missing or a column cannot be queried.
        """
        if not fixture_path.is_file():
            raise HTTPException(status_code=503, detail="Run 'pixi run -e dev fixture-parquet' to create example data")
        try:
            return fetch_parquet_rows(request, fixture_path, tie_break_column="id")
        except InvalidColumnError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @viewer_app.get("/api/example/schema")
    def get_example_schema() -> ResultSchema:
        """Return the generated Parquet columns in source order.

        Returns:
            Column names and DuckDB types for this example dataset.

        Raises:
            HTTPException: If the local fixture has not been generated yet.
        """
        if not fixture_path.is_file():
            raise HTTPException(status_code=503, detail="Run 'pixi run -e dev fixture-parquet' to create example data")
        return fetch_parquet_schema(fixture_path)

    @viewer_app.get("/api/example/values")
    def get_example_column_values(column: str) -> ValueOptionsResult:
        """Return bounded distinct choices for one string column.

        Args:
            column: Column to inspect in the generated Parquet file.

        Returns:
            Distinct choices or a too-many-values signal.

        Raises:
            HTTPException: If the fixture or requested string column is unavailable.
        """
        if not fixture_path.is_file():
            raise HTTPException(status_code=503, detail="Run 'pixi run -e dev fixture-parquet' to create example data")
        try:
            return fetch_parquet_values(fixture_path, column)
        except InvalidColumnError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    return viewer_app


app = create_app()
