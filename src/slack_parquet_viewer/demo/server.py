"""Serve the generated example Parquet file through the demo API."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException

from slack_parquet_viewer.data.sql_query import InvalidSqlError
from slack_parquet_viewer.data.sql_snapshot import SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from slack_parquet_viewer.demo.fixture import DEFAULT_FIXTURE_PATH
from slack_parquet_viewer.demo.session_manager import DemoSessionManager
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.query_session import QueryRunResult, SnapshotRowRequest, SnapshotValuesRequest
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.schema import ResultSchema
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.worker.session import WorkerOutputTooLargeError, WorkerProcessError, WorkerTimeoutError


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

    @viewer_app.post("/api/example/query/run")
    async def run_example_sql(request: QueryRowRequest) -> QueryRunResult:
        """Store one SQL SELECT over the fixture and return its first block."""
        if not fixture_path.is_file():
            raise HTTPException(status_code=503, detail="Run 'pixi run -e dev fixture-parquet' to create example data")
        try:
            return await session_manager.run_query(request)
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except SqlSnapshotTooLargeError as error:
            raise HTTPException(status_code=413, detail=str(error)) from error
        except WorkerOutputTooLargeError as error:
            raise HTTPException(status_code=413, detail="Query block is too large to preview") from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail="SQL query timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error

    @viewer_app.post("/api/example/query/rows")
    async def get_example_query_rows(request: SnapshotRowRequest) -> RowBlock:
        """Page one stored SQL result with the current grid state."""
        if not fixture_path.is_file():
            raise HTTPException(status_code=503, detail="Run 'pixi run -e dev fixture-parquet' to create example data")
        try:
            return await session_manager.fetch_query_rows(request)
        except UnknownSqlSnapshotError as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
        except InvalidSqlError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except WorkerOutputTooLargeError as error:
            raise HTTPException(status_code=413, detail="Query block is too large to preview") from error
        except WorkerTimeoutError as error:
            raise HTTPException(status_code=504, detail="SQL query timed out") from error
        except WorkerProcessError as error:
            raise HTTPException(status_code=503, detail="Row worker unavailable; retry") from error

    @viewer_app.post("/api/example/query/values")
    async def get_example_query_values(request: SnapshotValuesRequest) -> ValueOptionsResult:
        """Return bounded choices from one stored SQL result column."""
        if not fixture_path.is_file():
            raise HTTPException(status_code=503, detail="Run 'pixi run -e dev fixture-parquet' to create example data")
        try:
            return await session_manager.fetch_query_values(request)
        except UnknownSqlSnapshotError as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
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
