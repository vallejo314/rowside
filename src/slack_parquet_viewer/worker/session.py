"""Exchange bounded requests with one isolated worker process."""

import asyncio
import math
from abc import ABC, abstractmethod
from types import TracebackType
from typing import Self

from pydantic import BaseModel, ValidationError

from slack_parquet_viewer.data.parquet_query import InvalidColumnError
from slack_parquet_viewer.data.sql_query import InvalidSqlError
from slack_parquet_viewer.domain.query_request import QueryRowRequest, QueryValuesRequest
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest
from slack_parquet_viewer.domain.schema import ResultSchema
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.worker.protocol import (
    WorkerErrorResponse,
    WorkerQueryRowsRequest,
    WorkerQueryValuesRequest,
    WorkerRowsRequest,
    WorkerSchemaRequest,
    WorkerValuesRequest,
    WorkerValuesResponse,
)

DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_TIMEOUT_SECONDS = 600.0


class WorkerTimeoutError(TimeoutError):
    """Signal that worker startup or a request exceeded its deadline."""


class WorkerProcessError(RuntimeError):
    """Signal that the worker failed or returned an invalid response."""


class WorkerOutputTooLargeError(WorkerProcessError):
    """Signal that a worker response cannot fit within the byte limit."""


class WorkerSession(ABC):
    """Serialize typed requests through a reusable isolated child process."""

    def __init__(self, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> None:
        """Validate the default request deadline without starting a child."""
        self._timeout_seconds = _validate_timeout(timeout_seconds)
        self._process: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._closed = False

    @property
    def process_id(self) -> int | None:
        """Return the child PID when a worker is running."""
        return self._process.pid if self.is_running and self._process is not None else None

    @property
    def is_running(self) -> bool:
        """Report whether the session has a live child."""
        return not self._closed and self._process is not None and self._process.returncode is None

    @abstractmethod
    async def start(self) -> Self:
        """Start the isolated child and complete its protocol handshake."""

    async def __aenter__(self) -> Self:
        """Start the worker when entering an async context."""
        return await self.start()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close the worker when the async context exits."""
        await self.close()

    async def fetch_rows(self, request: RowRequest, *, timeout_seconds: float | None = None) -> RowBlock:
        """Fetch one source row block through the serialized worker connection."""
        return await self._request(WorkerRowsRequest(request=request), RowBlock, timeout_seconds=timeout_seconds)

    async def fetch_schema(self, *, timeout_seconds: float | None = None) -> ResultSchema:
        """Read the assigned source's columns through the worker."""
        return await self._request(WorkerSchemaRequest(), ResultSchema, timeout_seconds=timeout_seconds)

    async def fetch_query_rows(self, request: QueryRowRequest, *, timeout_seconds: float | None = None) -> RowBlock:
        """Fetch one SQL result block from the current worker session."""
        return await self._request(WorkerQueryRowsRequest(request=request), RowBlock, timeout_seconds=timeout_seconds)

    async def fetch_query_values(
        self, request: QueryValuesRequest, *, timeout_seconds: float | None = None
    ) -> ValueOptionsResult:
        """Read string choices from a SQL result through the worker."""
        response = await self._request(
            WorkerQueryValuesRequest(request=request), WorkerValuesResponse, timeout_seconds=timeout_seconds
        )
        return response.result

    async def fetch_values(self, column: str, *, timeout_seconds: float | None = None) -> ValueOptionsResult:
        """Read complete picker choices or a fallback signal from the worker."""
        response = await self._request(
            WorkerValuesRequest(column=column), WorkerValuesResponse, timeout_seconds=timeout_seconds
        )
        return response.result

    async def close(self) -> None:
        """Stop the child and release its resources."""
        async with self._lock:
            await self._stop(force=False)

    async def _request[ResponseModel: BaseModel](
        self,
        command: BaseModel,
        response_model: type[ResponseModel],
        *,
        timeout_seconds: float | None,
    ) -> ResponseModel:
        """Serialize a worker request and include lock wait in its deadline."""
        deadline = self._timeout_seconds if timeout_seconds is None else _validate_timeout(timeout_seconds)
        deadline_at = asyncio.get_running_loop().time() + deadline
        acquired = False
        try:
            async with asyncio.timeout_at(deadline_at):
                acquired = await self._lock.acquire()
        except TimeoutError as error:
            if acquired:
                self._lock.release()
            raise WorkerTimeoutError("Row worker request waited too long for its session") from error
        try:
            if not self.is_running:
                raise WorkerProcessError("Row worker is not running")
            try:
                async with asyncio.timeout_at(deadline_at):
                    await self._write_line(command.model_dump_json())
                    response = await self._read_line()
            except TimeoutError as error:
                await self._stop(force=True)
                raise WorkerTimeoutError("Row worker exceeded its deadline") from error
            except asyncio.CancelledError:
                await self._stop(force=True)
                raise
            except (BrokenPipeError, ConnectionResetError, ValueError) as error:
                await self._stop(force=True)
                raise WorkerProcessError("Row worker communication failed") from error
            if not response:
                await self._stop(force=True)
                raise WorkerProcessError("Row worker exited before responding")
            try:
                return response_model.model_validate_json(response)
            except ValidationError as error:
                try:
                    worker_error = WorkerErrorResponse.model_validate_json(response)
                except ValidationError:
                    await self._stop(force=True)
                    raise WorkerProcessError("Row worker returned an invalid block") from error
                if worker_error.code == "invalid_column":
                    raise InvalidColumnError("Unknown or incompatible requested column") from error
                if worker_error.code == "invalid_sql":
                    raise InvalidSqlError(worker_error.detail or "Could not run SQL") from error
                raise WorkerOutputTooLargeError("Worker response exceeds the byte limit") from error
        finally:
            self._lock.release()

    async def _write_line(self, payload: str) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise WorkerProcessError("Row worker has no input pipe")
        process.stdin.write(payload.encode("utf-8") + b"\n")
        await process.stdin.drain()

    async def _read_line(self) -> bytes:
        process = self._process
        if process is None or process.stdout is None:
            raise WorkerProcessError("Row worker has no output pipe")
        return await process.stdout.readline()

    @abstractmethod
    async def _stop(self, *, force: bool) -> None:
        """Stop the process and remove resources owned by this session."""


def _validate_timeout(timeout_seconds: float) -> float:
    """Reject deadlines that are indefinite or longer than ten minutes."""
    if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= MAX_TIMEOUT_SECONDS:
        raise ValueError(f"Worker timeout must be greater than zero and at most {MAX_TIMEOUT_SECONDS:g} seconds")
    return timeout_seconds
