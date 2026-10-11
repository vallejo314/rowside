"""Serve the generated example Parquet file through the demo API."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query

from slack_parquet_viewer.data.parquet_query import InvalidColumnError
from slack_parquet_viewer.data.sql_query import InvalidSqlError
from slack_parquet_viewer.demo.fixture import DEFAULT_FIXTURE_PATH
from slack_parquet_viewer.demo.session_manager import DemoSessionManager
from slack_parquet_viewer.domain.query_request import QueryRowRequest, QueryValuesRequest
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest
from slack_parquet_viewer.domain.schema import ResultSchema
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.worker.runner import WorkerOutputTooLargeError, WorkerProcessError, WorkerTimeoutError


def create_app(fixture_path: Path = DEFAULT_FIXTURE_PATH) -> FastAPI:
    """Build an example API bound to one generated Parquet fixture.

    Args:
        fixture_path: Trusted local fixture path; never taken from a request.

    Returns:
        A FastAPI app that serves blocks from that fixture.
    """
    session_manager = DemoSessionManager(fixture_path)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Close the lazy row worker when the demo API stops."""
        try:
            yield
        finally:
            await session_manager.close()

    viewer_app = FastAPI(title="Slack Parquet Viewer example API", lifespan=lifespan)

    @viewer_app.post("/api/example/rows")
    async def query_example_rows(request: RowRequest) -> RowBlock:
        """Fetch a filtered row block from generated Parquet data.

        Args:
            request: Requested half-open range, sort, and column filters.

        Returns:
            Rows in the requested range and whether the result is exhausted.

        Raises:
            HTTPException: If the fixture is missing or the worker cannot serve the block.
        """
        if not fixture_path.is_file():
            raise HTTPException(status_code=503, detail="Run 'pixi run -e dev fixture-parquet' to create example data")
        try:
            return await session_manager.fetch_rows(request)
        except InvalidColumnError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except WorkerOutputTooLargeError as error:
            raise HTTPException(status_code=413, detail="Row block is too large to preview") from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail="Row request timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error

    @viewer_app.get("/api/example/schema")
    async def get_example_schema() -> ResultSchema:
        """Return the generated Parquet columns in source order.

        Returns:
            Column names and DuckDB types for this example dataset.

        Raises:
            HTTPException: If the fixture is unavailable or the worker cannot read its schema.
        """
        if not fixture_path.is_file():
            raise HTTPException(status_code=503, detail="Run 'pixi run -e dev fixture-parquet' to create example data")
        try:
            return await session_manager.fetch_schema()
        except WorkerOutputTooLargeError as error:
            raise HTTPException(status_code=413, detail="Schema is too large to preview") from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail="Schema request timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error

    @viewer_app.post("/api/example/query/rows")
    async def query_example_sql(request: QueryRowRequest) -> RowBlock:
        """Run one SQL SELECT over the generated fixture and return a row block."""
        if not fixture_path.is_file():
            raise HTTPException(status_code=503, detail="Run 'pixi run -e dev fixture-parquet' to create example data")
        try:
            return await session_manager.fetch_query_rows(request)
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except WorkerOutputTooLargeError as error:
            raise HTTPException(status_code=413, detail="Query block is too large to preview") from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail="SQL query timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error

    @viewer_app.get("/api/example/values")
    async def get_example_column_values(column: str = Query(min_length=1)) -> ValueOptionsResult:
        """Return complete choices or a text-filter fallback for one column.

        Args:
            column: Column to inspect in the generated Parquet file.

        Returns:
            Distinct choices or a reason to use the text filter.

        Raises:
            HTTPException: If the fixture, column, or worker is unavailable.
        """
        if not fixture_path.is_file():
            raise HTTPException(status_code=503, detail="Run 'pixi run -e dev fixture-parquet' to create example data")
        try:
            return await session_manager.fetch_values(column)
        except InvalidColumnError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except WorkerOutputTooLargeError as error:
            raise HTTPException(status_code=413, detail="Value choices are too large to preview") from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail="Value choices request timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error

    @viewer_app.post("/api/example/query/values")
    async def get_example_query_values(request: QueryValuesRequest) -> ValueOptionsResult:
        """Return bounded choices from one string column in the SQL result."""
        if not fixture_path.is_file():
            raise HTTPException(status_code=503, detail="Run 'pixi run -e dev fixture-parquet' to create example data")
        try:
            return await session_manager.fetch_query_values(request)
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except WorkerOutputTooLargeError as error:
            raise HTTPException(status_code=413, detail="Query choices are too large to preview") from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail="Query choices request timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error

    return viewer_app


app = create_app()
