"""Docker-backed file-worker session over `aiodocker` attach streams.

Defines `ContainerWorkerSession`. Launches a constrained container via
`ContainerLifecycle`, completes the `WorkerStart` / `READY` handshake, and
reads bounded newline-delimited JSON responses from stdout.
"""

import asyncio
import json
from pathlib import Path
from typing import Self
from uuid import uuid4

from aiodocker.stream import Stream
from pydantic import ValidationError

from rowside.domain.source_reader import FileReader, ParquetReader
from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.container.lifecycle import ContainerLifecycle
from rowside.worker.container.runtime import (
    CONTAINER_EXPORT_PATH,
    CONTAINER_SCRATCH_PATH,
    CONTAINER_SOURCE_PATH,
    DOCKER_STDOUT_STREAM,
    docker_worker_config,
)
from rowside.worker.errors import (
    InvalidSourceError,
    WorkerOutputTooLargeError,
    WorkerProcessError,
    WorkerTimeoutError,
)
from rowside.worker.protocol import WorkerErrorResponse
from rowside.worker.session import DEFAULT_TIMEOUT_SECONDS, WorkerSession

_STARTUP_TIMEOUT_SECONDS = 20.0


class ContainerWorkerSession(WorkerSession):
    """Run one Docker-isolated file worker across requests until closed.

    Assigns a unique `spv-worker-<uuid>` container name and ignores non-stdout
    frames (`stream != 1`). Each stdout response line is capped at
    `limits.max_response_bytes + 1` bytes, raising `WorkerOutputTooLargeError`
    if exceeded.
    """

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
        self._lifecycle = ContainerLifecycle(
            f"spv-worker-{uuid4().hex}", docker_worker_config(path, image=image, limits=self._limits)
        )
        self._reader = reader if reader is not None else ParquetReader()
        self._stream: Stream | None = None
        self._started = False
        self._read_buffer = bytearray()
        self._max_response_bytes = self._limits.max_response_bytes
        self._ready = False

    @property
    def container_name(self) -> str:
        """Return the name used for forced removal and diagnostics."""
        return self._lifecycle.name

    @property
    def is_running(self) -> bool:
        """Report whether the worker attachment is ready for requests."""
        return not self._closed and self._ready

    async def start(self) -> Self:
        """Start the container, send `WorkerStart`, and wait for the `READY` line.

        Single-use: raises `WorkerProcessError` if already started or closed.
        Enforces a 20-second startup timeout (`WorkerTimeoutError`). Maps a
        startup `WorkerErrorResponse(code="invalid_source")` to
        `InvalidSourceError`; any timeout, error, or cancellation stops and
        cleans up the container before raising (wrapping unexpected startup
        errors in `WorkerProcessError`).
        """
        if self._started or self._closed:
            raise WorkerProcessError("Container worker session cannot be restarted")
        self._started = True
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
                self._stream = await self._lifecycle.start()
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
            if self._closed:
                raise WorkerProcessError("Container worker closed during startup")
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
        """Close the protocol, then finish the owned Docker cleanup."""
        self._closed = True
        self._ready = False
        await self._lifecycle.close()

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
        while True:
            newline = self._read_buffer.find(b"\n")
            line_size = newline + 1 if newline >= 0 else len(self._read_buffer)
            if line_size > self._max_response_bytes + 1:
                raise WorkerOutputTooLargeError("Worker response exceeds the byte limit")
            if newline >= 0:
                line = bytes(self._read_buffer[: newline + 1])
                del self._read_buffer[: newline + 1]
                return line
            try:
                message = await stream.read_out()
            except Exception as error:
                raise WorkerProcessError("Row worker communication failed") from error
            if message is None:
                return b""
            if message.stream == DOCKER_STDOUT_STREAM:
                self._read_buffer.extend(message.data)
