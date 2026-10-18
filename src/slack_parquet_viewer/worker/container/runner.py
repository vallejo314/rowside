"""Supervise a reusable worker container through the async Docker API."""

import asyncio
import json
import logging
from pathlib import Path
from typing import Self
from uuid import uuid4

import aiodocker
from aiodocker.containers import DockerContainer
from aiodocker.exceptions import DockerError
from aiodocker.stream import Stream
from pydantic import ValidationError

from slack_parquet_viewer.domain.source_reader import FileReader, ParquetReader
from slack_parquet_viewer.domain.worker_limits import WorkerLimits
from slack_parquet_viewer.worker.container.runtime import (
    CONTAINER_EXPORT_PATH,
    CONTAINER_SCRATCH_PATH,
    CONTAINER_SOURCE_PATH,
    docker_worker_config,
)
from slack_parquet_viewer.worker.errors import (
    InvalidSourceError,
    WorkerOutputTooLargeError,
    WorkerProcessError,
    WorkerTimeoutError,
)
from slack_parquet_viewer.worker.protocol import WorkerErrorResponse
from slack_parquet_viewer.worker.session import DEFAULT_TIMEOUT_SECONDS, WorkerSession

_STARTUP_TIMEOUT_SECONDS = 20.0
_DOCKER_CONTROL_TIMEOUT_SECONDS = 5.0
_CREATE_SETTLE_TIMEOUT_SECONDS = 5.0
_LATE_REMOVAL_ATTEMPTS = 3
_REMOVAL_RETRY_SECONDS = 0.1
_LOGGER = logging.getLogger(__name__)


class ContainerWorkerSession(WorkerSession):
    """Keep one Docker-isolated worker attached across nearby requests."""

    def __init__(
        self,
        path: Path,
        *,
        image: str,
        reader: FileReader | None = None,
        limits: WorkerLimits | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        """Validate a trusted source and assign a unique container name.

        Args:
            path: Local file that Docker can mount read-only.
            image: Prebuilt worker image supplied by the caller.
            reader: Reader for the assigned file; defaults to Parquet.
            limits: Worker resource and export bounds.
            timeout_seconds: Default request deadline, capped at ten minutes.

        Raises:
            FileNotFoundError: If the source file is missing.
            ValueError: If the source, image, or deadline is invalid.
        """
        self._limits = limits if limits is not None else WorkerLimits()
        super().__init__(timeout_seconds, export_timeout_seconds=self._limits.export_timeout_seconds)
        self._name = f"spv-worker-{uuid4().hex}"
        self._config = docker_worker_config(path, image=image, limits=self._limits)
        self._reader = reader if reader is not None else ParquetReader()
        self._docker: aiodocker.Docker | None = None
        self._container: DockerContainer | None = None
        self._stream: Stream | None = None
        self._create_task: asyncio.Task[DockerContainer] | None = None
        self._cleanup_task: asyncio.Task[None] | None = None
        self._late_cleanup_task: asyncio.Task[None] | None = None
        self._read_buffer = bytearray()
        self._max_response_bytes = self._limits.max_response_bytes
        self._ready = False

    @property
    def container_name(self) -> str:
        """Return the name used for forced removal and diagnostics."""
        return self._name

    @property
    def is_running(self) -> bool:
        """Report whether the worker attachment is ready for requests."""
        return not self._closed and self._ready

    async def start(self) -> Self:
        """Create, attach, and start the worker before its protocol handshake."""
        if self._docker is not None or self._closed:
            raise WorkerProcessError("Container worker session cannot be restarted")
        start_payload = json.dumps(
            {
                "source": {
                    "path": CONTAINER_SOURCE_PATH,
                    "reader": self._reader.model_dump(mode="json"),
                },
                "scratch_directory": CONTAINER_SCRATCH_PATH,
                "export_directory": CONTAINER_EXPORT_PATH,
                "limits": self._limits.model_dump(mode="json"),
            }
        )
        try:
            async with asyncio.timeout(_STARTUP_TIMEOUT_SECONDS):
                self._docker = aiodocker.Docker()
                self._create_task = asyncio.create_task(self._docker.containers.create(self._config, name=self._name))
                self._container = await asyncio.shield(self._create_task)
                self._stream = self._container.attach(stdin=True, stdout=True, stderr=False)
                await self._stream.__aenter__()
                await self._container.start()
                await self._write_line(start_payload)
                handshake = await self._read_line()
                if handshake != b"READY\n":
                    try:
                        error_response = WorkerErrorResponse.model_validate_json(handshake)
                    except ValidationError:
                        raise WorkerProcessError("Container worker did not accept its source") from None
                    if error_response.code == "invalid_source":
                        raise InvalidSourceError("Assigned file cannot be previewed")
                    raise WorkerProcessError("Container worker did not accept its source")
            self._ready = True
        except TimeoutError as error:
            await self._stop()
            raise WorkerTimeoutError("Container worker did not start within its deadline") from error
        except WorkerProcessError:
            await self._stop()
            raise
        except Exception as error:
            await self._stop()
            raise WorkerProcessError("Could not start container worker") from error
        except BaseException:
            await self._stop()
            raise
        return self

    async def _stop(self) -> None:
        """Finish Docker cleanup even if the caller is cancelled."""
        self._closed = True
        self._ready = False
        if self._cleanup_task is None or (self._cleanup_task.done() and self._cleanup_task.exception() is not None):
            self._cleanup_task = asyncio.create_task(self._cleanup())
        try:
            await asyncio.shield(self._cleanup_task)
        except asyncio.CancelledError:
            await self._cleanup_task
            raise

    async def _cleanup(self) -> None:
        """Close the attachment and remove the worker by its unique name."""
        try:
            if self._container is None and self._create_task is not None:
                try:
                    async with asyncio.timeout(_CREATE_SETTLE_TIMEOUT_SECONDS):
                        self._container = await asyncio.shield(self._create_task)
                except TimeoutError:
                    self._create_task.add_done_callback(self._schedule_late_cleanup)
                    self._create_task.cancel()
                    await self._remove_container()
                    return
                except Exception:
                    pass
            try:
                if self._stream is not None:
                    await self._stream.close()
            finally:
                if self._docker is not None:
                    await self._remove_container()
        finally:
            if self._docker is not None:
                await self._docker.close()

    def _schedule_late_cleanup(self, create_task: asyncio.Task[DockerContainer]) -> None:
        """Reconcile a Docker create call that finished after startup returned."""
        self._late_cleanup_task = asyncio.create_task(self._finish_late_create(create_task))

    async def _finish_late_create(self, create_task: asyncio.Task[DockerContainer]) -> None:
        """Remove a container that may have appeared after the cleanup deadline."""
        try:
            await create_task
        except (asyncio.CancelledError, Exception):
            pass
        for attempt in range(_LATE_REMOVAL_ATTEMPTS):
            try:
                if await self._remove_container():
                    return
            except WorkerProcessError:
                if attempt + 1 == _LATE_REMOVAL_ATTEMPTS:
                    _LOGGER.exception("Could not remove late worker container %s", self._name)
                    return
            await asyncio.sleep(0.2 * (attempt + 1))

    async def _remove_container(self) -> bool:
        """Force-remove this session's container, tolerating Docker auto-removal."""
        try:
            docker = aiodocker.Docker()
        except Exception as error:
            raise WorkerProcessError("Could not contact Docker to remove worker container") from error
        try:
            removal_in_progress = False
            try:
                async with asyncio.timeout(_DOCKER_CONTROL_TIMEOUT_SECONDS):
                    while True:
                        try:
                            await docker.containers.container(self._name).delete(force=True)
                        except DockerError as error:
                            if error.status == 404:
                                return removal_in_progress
                            message = error.message.casefold()
                            if error.status != 409 or not (
                                "removal of container" in message and "already in progress" in message
                            ):
                                raise
                            removal_in_progress = True
                            await asyncio.sleep(_REMOVAL_RETRY_SECONDS)
                        else:
                            return True
            except DockerError as error:
                raise WorkerProcessError("Could not remove worker container") from error
            except TimeoutError as error:
                raise WorkerProcessError("Timed out removing worker container") from error
            except Exception as error:
                raise WorkerProcessError("Could not contact Docker to remove worker container") from error
        finally:
            await docker.close()

    async def _write_line(self, payload: str) -> None:
        stream = self._stream
        if stream is None:
            raise WorkerProcessError("Row worker has no input stream")
        try:
            await stream.write_in(payload.encode("utf-8") + b"\n")
        except Exception as error:
            raise WorkerProcessError("Row worker communication failed") from error

    async def _read_line(self) -> bytes:
        stream = self._stream
        if stream is None:
            raise WorkerProcessError("Row worker has no output stream")
        while b"\n" not in self._read_buffer:
            try:
                message = await stream.read_out()
            except Exception as error:
                raise WorkerProcessError("Row worker communication failed") from error
            if message is None:
                return b""
            if message.stream == 1:
                self._read_buffer.extend(message.data)
            if len(self._read_buffer) > self._max_response_bytes + 1:
                raise WorkerOutputTooLargeError("Worker response exceeds the byte limit")
        line, _, rest = self._read_buffer.partition(b"\n")
        self._read_buffer = bytearray(rest)
        return bytes(line) + b"\n"
