"""Supervise a reusable worker container on a Docker-enabled host."""

import asyncio
import json
import logging
import subprocess
from pathlib import Path
from typing import Self
from uuid import uuid4

from slack_parquet_viewer.worker.container_runtime import (
    CONTAINER_SCRATCH_PATH,
    CONTAINER_SOURCE_PATH,
    docker_worker_command,
)
from slack_parquet_viewer.worker.protocol import MAX_RESPONSE_BYTES
from slack_parquet_viewer.worker.session import (
    DEFAULT_TIMEOUT_SECONDS,
    WorkerProcessError,
    WorkerSession,
    WorkerTimeoutError,
)

_STARTUP_TIMEOUT_SECONDS = 20.0
_SHUTDOWN_TIMEOUT_SECONDS = 2.0
_DOCKER_CONTROL_TIMEOUT_SECONDS = 5.0
_SPAWN_SETTLE_TIMEOUT_SECONDS = 5.0
_LATE_REMOVAL_ATTEMPTS = 3
_LOGGER = logging.getLogger(__name__)


class ContainerWorkerSession(WorkerSession):
    """Keep one Docker-isolated worker alive across nearby requests."""

    def __init__(
        self,
        path: Path,
        *,
        tie_break_column: str,
        image: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        """Validate a trusted source and assign a unique container name.

        Args:
            path: Local Parquet file that Docker can mount read-only.
            tie_break_column: Unique source column for stable unsorted pages.
            image: Prebuilt worker image selected by the host supervisor.
            timeout_seconds: Default request deadline, capped at ten minutes.

        Raises:
            FileNotFoundError: If the source file is missing.
            ValueError: If the source, image, or deadline is invalid.
        """
        super().__init__(timeout_seconds)
        if not tie_break_column:
            raise ValueError("Container tie-break column must not be empty")
        self._name = f"spv-worker-{uuid4().hex}"
        self._command = docker_worker_command(path, image=image, name=self._name)
        self._tie_break_column = tie_break_column
        self._spawn_task: asyncio.Task[asyncio.subprocess.Process] | None = None
        self._cleanup_task: asyncio.Task[None] | None = None
        self._late_cleanup_task: asyncio.Task[None] | None = None

    @property
    def container_name(self) -> str:
        """Return the name used for forced removal and diagnostics."""
        return self._name

    async def start(self) -> Self:
        """Launch the container and wait for its protocol handshake."""
        if self._process is not None or self._closed:
            raise WorkerProcessError("Container worker session cannot be restarted")
        start_payload = json.dumps(
            {
                "source": {"path": CONTAINER_SOURCE_PATH, "tie_break_column": self._tie_break_column},
                "scratch_directory": CONTAINER_SCRATCH_PATH,
            }
        )
        try:
            async with asyncio.timeout(_STARTUP_TIMEOUT_SECONDS):
                self._spawn_task = asyncio.create_task(
                    asyncio.create_subprocess_exec(
                        *self._command,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        limit=MAX_RESPONSE_BYTES + 1,  # Include the newline delimiter.
                    )
                )
                self._process = await asyncio.shield(self._spawn_task)
                await self._write_line(start_payload)
                if await self._read_line() != b"READY\n":
                    raise WorkerProcessError("Container worker did not accept its source")
        except TimeoutError as error:
            await self._stop(force=True)
            raise WorkerTimeoutError("Container worker did not start within its deadline") from error
        except BaseException:
            await self._stop(force=True)
            raise
        return self

    async def _stop(self, *, force: bool) -> None:
        """Finish Docker cleanup even if the caller is cancelled."""
        self._closed = True
        if self._cleanup_task is None or (self._cleanup_task.done() and self._cleanup_task.exception() is not None):
            self._cleanup_task = asyncio.create_task(self._cleanup(force=force))
        try:
            await asyncio.shield(self._cleanup_task)
        except asyncio.CancelledError:
            await self._cleanup_task
            raise

    async def _cleanup(self, *, force: bool) -> None:
        """Stop the attached CLI and remove the named container."""
        process = self._process
        if process is None and self._spawn_task is not None:
            try:
                async with asyncio.timeout(_SPAWN_SETTLE_TIMEOUT_SECONDS):
                    process = await asyncio.shield(self._spawn_task)
            except TimeoutError:
                self._spawn_task.add_done_callback(self._schedule_late_cleanup)
                self._spawn_task.cancel()
                await self._remove_container()
                return
            except OSError:
                return
            self._process = process
        if process is None:
            return
        if process.stdin is not None:
            process.stdin.close()
        if process.returncode is None and not force:
            try:
                async with asyncio.timeout(_SHUTDOWN_TIMEOUT_SECONDS):
                    await process.wait()
            except TimeoutError:
                pass
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
        await self._remove_container()

    def _schedule_late_cleanup(self, spawn_task: asyncio.Task[asyncio.subprocess.Process]) -> None:
        """Reconcile a Docker launch that finished after startup returned."""
        self._late_cleanup_task = asyncio.create_task(self._finish_late_spawn(spawn_task))

    async def _finish_late_spawn(self, spawn_task: asyncio.Task[asyncio.subprocess.Process]) -> None:
        """Remove a container whose Docker CLI arrived after the cleanup deadline."""
        try:
            self._process = await spawn_task
        except (asyncio.CancelledError, OSError):
            return
        for attempt in range(_LATE_REMOVAL_ATTEMPTS):
            try:
                await self._cleanup(force=True)
                return
            except (OSError, WorkerProcessError):
                if attempt + 1 == _LATE_REMOVAL_ATTEMPTS:
                    _LOGGER.exception("Could not remove late worker container %s", self._name)
                else:
                    await asyncio.sleep(0.2 * (attempt + 1))

    async def _remove_container(self) -> None:
        """Force-remove this session's container, tolerating an earlier `--rm`."""
        command: asyncio.subprocess.Process | None = None
        try:
            async with asyncio.timeout(_DOCKER_CONTROL_TIMEOUT_SECONDS):
                command = await asyncio.create_subprocess_exec(
                    "docker",
                    "container",
                    "rm",
                    "-f",
                    self._name,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                _stdout, stderr = await command.communicate()
        except TimeoutError as error:
            if command is not None and command.returncode is None:
                command.kill()
                await command.wait()
            raise WorkerProcessError("Timed out removing worker container") from error
        assert command is not None
        if command.returncode != 0 and b"No such container" not in stderr:
            raise WorkerProcessError("Could not remove worker container")
