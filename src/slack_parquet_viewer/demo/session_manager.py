"""Manage the row-worker session used by the generated demo fixture."""

import asyncio
from pathlib import Path

from slack_parquet_viewer.domain.query_request import QueryRowRequest, QueryValuesRequest
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest
from slack_parquet_viewer.domain.schema import ResultSchema
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.worker.runner import RowWorkerSession, WorkerProcessError, WorkerTimeoutError


class DemoSessionManager:
    """Keep one reusable Parquet worker session for the demo fixture.

    The session owns the subprocess, limits, and cleanup. This manager starts
    it on demand, reuses it across requests, replaces it after process exit,
    and closes it when the demo API shuts down.
    """

    def __init__(self, path: Path) -> None:
        """Record the fixed example source without starting a process."""
        self._path = path
        self._start_lock = asyncio.Lock()
        self._session: RowWorkerSession | None = None

    async def fetch_rows(self, request: RowRequest) -> RowBlock:
        """Start a worker on demand and fetch one row block from it."""
        session = await self._get_session()
        return await session.fetch_rows(request)

    async def fetch_schema(self) -> ResultSchema:
        """Read the demo fixture's columns from the reusable worker."""
        session = await self._get_session()
        return await session.fetch_schema()

    async def fetch_query_rows(self, request: QueryRowRequest) -> RowBlock:
        """Run SQL against the demo fixture through the reusable worker."""
        session = await self._get_session()
        return await session.fetch_query_rows(request)

    async def fetch_query_values(self, request: QueryValuesRequest) -> ValueOptionsResult:
        """Read picker choices from a SQL result through the reusable worker."""
        session = await self._get_session()
        return await session.fetch_query_values(request)

    async def fetch_values(self, column: str) -> ValueOptionsResult:
        """Read picker choices or a fallback signal through the current session."""
        session = await self._get_session()
        return await session.fetch_values(column)

    async def close(self) -> None:
        """Close the current worker when the demo API shuts down."""
        async with self._start_lock:
            session, self._session = self._session, None
            if session is not None:
                await session.close()

    async def _get_session(self) -> RowWorkerSession:
        """Reuse a live child or replace one stopped by a previous request."""
        async with self._start_lock:
            if self._session is not None and self._session.is_running:
                return self._session
            if self._session is not None:
                await self._session.close()
            session = RowWorkerSession(self._path, tie_break_column="id")
            try:
                await session.start()
            except (WorkerProcessError, WorkerTimeoutError):
                raise
            except OSError as error:
                raise WorkerProcessError("Could not start example row worker") from error
            self._session = session
            return session
