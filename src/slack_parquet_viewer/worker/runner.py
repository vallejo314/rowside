"""Supervise one Parquet worker across serialized requests."""

import asyncio
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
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
    MAX_RESPONSE_BYTES,
    RowWorkerSource,
    RowWorkerStart,
    WorkerErrorResponse,
    WorkerQueryRowsRequest,
    WorkerQueryValuesRequest,
    WorkerRowsRequest,
    WorkerSchemaRequest,
    WorkerValuesRequest,
    WorkerValuesResponse,
)
from slack_parquet_viewer.worker.windows_job import WindowsWorkerJob

DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_TIMEOUT_SECONDS = 600.0
_SHUTDOWN_TIMEOUT_SECONDS = 1.0
_WORKER_MODULE = "slack_parquet_viewer.worker.main"
_ALLOWED_ENV_KEYS = frozenset({"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR"})


class WorkerTimeoutError(TimeoutError):
    """Signal that a worker startup or row request exceeded its deadline."""


class WorkerProcessError(RuntimeError):
    """Signal that the worker failed or returned an invalid response."""


class WorkerOutputTooLargeError(WorkerProcessError):
    """Signal that a worker response cannot fit within the byte limit."""


class RowWorkerSession:
    """Use one child for rows and metadata from a trusted Parquet file."""

    def __init__(
        self,
        path: Path,
        *,
        tie_break_column: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        """Record the source and validate the default deadline without starting a child.

        Args:
            path: Caller-trusted path to a local Parquet file, accessed by the worker when it handles a row request.
            tie_break_column: Caller-supplied column known to be unique.
            timeout_seconds: Default row-request limit, capped at ten minutes.

        Raises:
            ValueError: If the deadline is not finite or outside the allowed range.
        """
        self._source = RowWorkerSource(path=path.resolve(), tie_break_column=tie_break_column)
        self._timeout_seconds = _validate_timeout(timeout_seconds)
        self._process: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._closed = False
        self._scratch_root = Path(tempfile.gettempdir()).resolve()
        self._scratch_path: Path | None = None
        self._job: WindowsWorkerJob | None = None

    @property
    def process_id(self) -> int | None:
        """Return the running child's PID for diagnostics."""
        return self._process.pid if self.is_running and self._process is not None else None

    @property
    def is_running(self) -> bool:
        """Report whether the session is open and its child process has not exited."""
        return not self._closed and self._process is not None and self._process.returncode is None

    async def start(self) -> Self:
        """Start the child and wait up to five seconds for it to accept its source.

        Returns:
            The running session.

        Raises:
            WorkerTimeoutError: If the child does not start within its deadline.
            WorkerProcessError: If this session was already started or closed.
        """
        if self._process is not None or self._closed:
            raise WorkerProcessError("Row worker session cannot be restarted")
        try:
            self._scratch_path = Path(
                tempfile.mkdtemp(prefix="slack-parquet-worker-", dir=self._scratch_root)
            ).resolve()
            start = RowWorkerStart(source=self._source, scratch_directory=self._scratch_path)
            async with asyncio.timeout(DEFAULT_TIMEOUT_SECONDS):
                self._process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-I",
                    "-B",
                    "-m",
                    _WORKER_MODULE,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env=_worker_environment(),
                    cwd=self._source.path.parent,
                    limit=MAX_RESPONSE_BYTES + 1,  # Include the newline delimiter.
                )
                if sys.platform == "win32":
                    self._job = WindowsWorkerJob()
                    self._job.attach(self._process.pid)
                await self._write_line(start.model_dump_json())
                if await self._read_line() != b"READY\n":
                    raise WorkerProcessError("Row worker did not accept its source")
        except TimeoutError as error:
            await self._stop(force=True)
            raise WorkerTimeoutError("Row worker did not start within its deadline") from error
        except BaseException:
            await self._stop(force=True)
            raise
        return self

    async def __aenter__(self) -> Self:
        """Start the session when used as an async context manager."""
        return await self.start()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close the child when the session ends."""
        await self.close()

    async def fetch_rows(self, request: RowRequest, *, timeout_seconds: float | None = None) -> RowBlock:
        """Fetch one row block through the session's serialized worker connection.

        Args:
            request: Validated range, sorts, and filters for one row block.
            timeout_seconds: Optional deadline capped at ten minutes; otherwise use the session default.

        Returns:
            The row block validated after transfer from the child.

        Raises:
            ValueError: If an override deadline is outside the allowed range.
            WorkerTimeoutError: If the child exceeds the request deadline.
            WorkerOutputTooLargeError: If the row block exceeds the response-byte limit.
            InvalidColumnError: If a requested sort or filter column is unavailable.
            WorkerProcessError: If the child is unavailable or returns an invalid block.
        """
        return await self._request(WorkerRowsRequest(request=request), RowBlock, timeout_seconds=timeout_seconds)

    async def fetch_schema(self, *, timeout_seconds: float | None = None) -> ResultSchema:
        """Read source columns through the same restricted worker connection.

        Args:
            timeout_seconds: Optional deadline capped at ten minutes; otherwise use the session default.

        Returns:
            The source columns in their original order.

        Raises:
            ValueError: If an override deadline is outside the allowed range.
            WorkerTimeoutError: If the command exceeds its deadline.
            WorkerOutputTooLargeError: If the schema exceeds the response limit.
            WorkerProcessError: If the child is unavailable or returns an invalid response.
        """
        return await self._request(WorkerSchemaRequest(), ResultSchema, timeout_seconds=timeout_seconds)

    async def fetch_query_rows(self, request: QueryRowRequest, *, timeout_seconds: float | None = None) -> RowBlock:
        """Fetch one SQL result block from the current worker session."""
        return await self._request(WorkerQueryRowsRequest(request=request), RowBlock, timeout_seconds=timeout_seconds)

    async def fetch_query_values(
        self, request: QueryValuesRequest, *, timeout_seconds: float | None = None
    ) -> ValueOptionsResult:
        """Read string choices from a SQL result through the current worker."""
        response = await self._request(
            WorkerQueryValuesRequest(request=request), WorkerValuesResponse, timeout_seconds=timeout_seconds
        )
        return response.result

    async def fetch_values(self, column: str, *, timeout_seconds: float | None = None) -> ValueOptionsResult:
        """Read complete picker choices or a fallback signal from the worker.

        Args:
            column: String column whose choices should be listed.
            timeout_seconds: Optional deadline capped at ten minutes; otherwise use the session default.

        Returns:
            Complete distinct choices, or a reason to use the text filter.

        Raises:
            ValueError: If an override deadline is outside the allowed range.
            InvalidColumnError: If the column is absent or not a string column.
            WorkerTimeoutError: If the command exceeds its deadline.
            WorkerOutputTooLargeError: If the response exceeds the byte limit.
            WorkerProcessError: If the child is unavailable or returns an invalid response.
        """
        response = await self._request(
            WorkerValuesRequest(column=column), WorkerValuesResponse, timeout_seconds=timeout_seconds
        )
        return response.result

    async def close(self) -> None:
        """Close the child and remove its scratch directory after it exits."""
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

    async def _stop(self, *, force: bool) -> None:
        """Reap the child and remove scratch on every exit path.

        Args:
            force: Skip the graceful shutdown wait after a timeout or failure.
        """
        process = self._process
        self._closed = True
        try:
            if process is None or process.returncode is not None:
                return
            if process.stdin is not None:
                process.stdin.close()
            if not force:
                try:
                    async with asyncio.timeout(_SHUTDOWN_TIMEOUT_SECONDS):
                        await process.wait()
                    return
                except TimeoutError:
                    pass
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
        except asyncio.CancelledError:
            if process is not None and process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await asyncio.shield(process.wait())
            raise
        finally:
            try:
                if self._job is not None:
                    self._job.close()
                    self._job = None
            finally:
                self._remove_scratch()

    def _remove_scratch(self) -> None:
        """Remove only a session directory inside the expected temporary root.

        Raises:
            WorkerProcessError: If the resolved directory escaped that root.
        """
        scratch = self._scratch_path
        if scratch is None:
            return
        resolved = scratch.resolve()
        if resolved.parent != self._scratch_root or not resolved.name.startswith("slack-parquet-worker-"):
            raise WorkerProcessError("Refusing to remove worker scratch outside its temporary root")
        try:
            shutil.rmtree(resolved)
        except FileNotFoundError:
            pass
        self._scratch_path = None


def _validate_timeout(timeout_seconds: float) -> float:
    """Reject deadlines that are indefinite or longer than ten minutes."""
    if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= MAX_TIMEOUT_SECONDS:
        raise ValueError(f"Worker timeout must be greater than zero and at most {MAX_TIMEOUT_SECONDS:g} seconds")
    return timeout_seconds


def _worker_environment() -> dict[str, str]:
    """Return only allowlisted process environment variables for the child."""
    return {key: value for key, value in os.environ.items() if key.upper() in _ALLOWED_ENV_KEYS}
