"""Multiplexed Docker session for one database worker container.

`DatabaseContainerSession` keeps one container attached across concurrent
callers, correlates out-of-order stdout responses by `request_id`, and delivers
targeted cancellations over stdin.
"""

import asyncio
import json
import logging
import ssl
from pathlib import Path
from typing import Any
from uuid import uuid4

from aiodocker.stream import Stream
from pydantic import SecretStr

from rowside.async_cleanup import complete_cleanup
from rowside.domain.db_resource import DatabaseResource
from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.container.lifecycle import ContainerLifecycle
from rowside.worker.container.runtime import (
    CONTAINER_CA_CERT_PATH,
    DEFAULT_PG_WORKER_IMAGE,
    DEFAULT_STARROCKS_WORKER_IMAGE,
    DOCKER_STDOUT_STREAM,
    docker_database_worker_config,
)
from rowside.worker.db_protocol import (
    DatabaseWorkerCancel,
    DatabaseWorkerRequest,
    DatabaseWorkerResponse,
    DatabaseWorkerStart,
)
from rowside.worker.errors import WorkerProcessError, WorkerTimeoutError

_STARTUP_SECONDS = 25
_REQUEST_SECONDS = 35
_CANCEL_SECONDS = 5
_LOGGER = logging.getLogger(__name__)


class DatabaseContainerSession:
    """Own one database worker container and multiplex concurrent requests over stdin/stdout.

    Single-use: cannot be restarted once started or closed (the supervisor
    replaces dead sessions). Defaults to `DEFAULT_PG_WORKER_IMAGE` or
    `DEFAULT_STARROCKS_WORKER_IMAGE` by `resource.kind` when `image` is
    omitted. Caps stdout response lines at `limits.max_response_bytes + 1024`;
    oversized or invalid stdout lines stop the session and fail pending
    requests.
    """

    def __init__(
        self,
        resource: DatabaseResource,
        *,
        root: Path,
        image: str | None = None,
        limits: WorkerLimits | None = None,
    ) -> None:
        """Configure the container lifecycle without opening Docker or reading host files.

        Raises `ValueError` if an explicit `image` is empty or starts with `-`.
        """
        self._resource = resource
        self._root = root
        self._limits = limits if limits is not None else WorkerLimits()
        if image is not None and (not image or image.startswith("-")):
            raise ValueError("Container image reference is invalid")
        self._image = (
            image
            if image is not None
            else (DEFAULT_PG_WORKER_IMAGE if resource.kind == "postgres" else DEFAULT_STARROCKS_WORKER_IMAGE)
        )
        self._container_name = f"rowside-{resource.kind}-{resource.id}-{uuid4().hex}"
        self._response_limit = self._limits.max_response_bytes + 1024
        self._lifecycle: ContainerLifecycle | None = None
        self._stream: Stream | None = None
        self._reader: asyncio.Task[None] | None = None
        self._close_task: asyncio.Task[None] | None = None
        self._write_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future[DatabaseWorkerResponse]] = {}
        self._buffer = bytearray()
        self._running = False
        self._started = False
        self._closed = False

    @property
    def container_name(self) -> str:
        """Return the owned container name for cleanup diagnostics."""
        return self._container_name

    @property
    def is_running(self) -> bool:
        """Report whether the attached worker can accept requests."""
        return self._running

    @property
    def active_count(self) -> int:
        """Count requests awaiting a correlated response."""
        return len(self._pending)

    async def start(self) -> None:
        """Verify network isolation, start the container, send the secret on stdin, and wait for `READY`.

        Reads the stripped password from `root / resource.password_file`
        (rejecting symlinks, unreadable files, or empty content with
        `WorkerProcessError`) and delivers it only inside the
        `DatabaseWorkerStart` stdin line, never via env vars or CLI args. When
        `resource.ca_cert_file` is configured, verifies it is a regular
        non-symlink file with parseable PEM (`WorkerProcessError` otherwise)
        and mounts it read-only at `CONTAINER_CA_CERT_PATH`. These host-file
        checks run before container creation without calling `close()`.

        Enforces a 25-second startup timeout, requires `resource.docker_network`
        to be internal with IPv6 disabled (plus
        `com.docker.network.bridge.gateway_mode_ipv4 == "isolated"` for
        `isolated_local` and `starrocks_demo`), and starts the background
        stdout reader once ready. If Docker startup or the handshake fails or
        is cancelled, calls `close()` (logging any cleanup error), wraps
        unexpected exceptions as `WorkerProcessError`, and re-raises
        `BaseException` (such as `CancelledError`).
        """
        if self._started or self._closed:
            raise WorkerProcessError("Database worker session cannot be restarted")
        self._started = True
        password = self._read_password()
        config, ca_cert_path = self._build_container_config()
        start = DatabaseWorkerStart(
            resource_id=self._resource.id,
            kind=self._resource.kind,
            host=self._resource.host,
            port=self._resource.port,
            connect_host=self._resource.connect_host,
            connect_port=self._resource.connect_port,
            ca_cert_path=ca_cert_path,
            database=self._resource.database,
            username=self._resource.username,
            password=SecretStr(password),
            transport=self._resource.transport,
            max_export_bytes=self._limits.max_export_bytes,
            max_response_bytes=self._limits.max_response_bytes,
            export_timeout_seconds=self._limits.export_timeout_seconds,
        )
        payload = start.model_dump(mode="json")
        payload["password"] = password
        lifecycle = ContainerLifecycle(self._container_name, config)
        self._lifecycle = lifecycle
        try:
            async with asyncio.timeout(_STARTUP_SECONDS):
                docker = lifecycle.connect()
                network = await (await docker.networks.get(self._resource.docker_network)).show()
                if not network.get("Internal") or network.get("EnableIPv6"):
                    raise WorkerProcessError("Database worker requires an internal Docker network")
                if self._resource.transport in {"isolated_local", "starrocks_demo"} and (
                    (network.get("Options") or {}).get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated"
                ):
                    raise WorkerProcessError("Local database network lacks an isolated gateway")
                self._stream = await lifecycle.start()
                await self._write(json.dumps(payload), startup=True)
                if await self._read_line() != b"READY\n":
                    raise WorkerProcessError("Database worker did not start")
            if self._closed:
                raise WorkerProcessError("Database worker closed during startup")
            self._running = True
            self._reader = asyncio.create_task(self._read_responses())
        except BaseException as error:
            try:
                await self.close()
            except Exception:
                _LOGGER.exception("Could not clean up database worker after failed startup")
            if isinstance(error, WorkerProcessError) or not isinstance(error, Exception):
                raise
            raise WorkerProcessError("Could not start database worker") from error

    async def request(self, request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        """Send one correlated request and await its matching response.

        Allows concurrent callers without serializing execution. Uses a
        35-second timeout (or `limits.export_timeout_seconds + 5` for
        `"export"`). On timeout (`WorkerTimeoutError`) or caller
        `CancelledError`, sends a shielded best-effort `cancel` before raising.

        Raises:
            WorkerProcessError: If the worker is not running, `request_id` is
                already active, or the worker stops mid-request.
            WorkerTimeoutError: If the request exceeds its deadline.
        """
        if not self._running:
            raise WorkerProcessError("Database worker is unavailable")
        if request.request_id in self._pending:
            raise WorkerProcessError("Database worker request ID is already active")
        loop = asyncio.get_running_loop()
        future: asyncio.Future[DatabaseWorkerResponse] = loop.create_future()
        self._pending[request.request_id] = future
        try:
            timeout = self._limits.export_timeout_seconds + 5 if request.operation == "export" else _REQUEST_SECONDS
            async with asyncio.timeout(timeout):
                await self._write(request.model_dump_json())
                return await asyncio.shield(future)
        except TimeoutError as error:
            await complete_cleanup(asyncio.create_task(self._cancel_request(request.request_id)))
            raise WorkerTimeoutError("Database worker request exceeded its deadline") from error
        except asyncio.CancelledError:
            await complete_cleanup(asyncio.create_task(self._cancel_request(request.request_id)))
            raise
        finally:
            self._pending.pop(request.request_id, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()

    async def cancel(self, request_id: str) -> None:
        """Send a targeted cancellation for `request_id` while leaving other requests running.

        No-op if the worker is not running. Times out after 5 seconds; if
        writing times out or fails, marks the worker stopped, fails all pending
        futures, and raises `WorkerProcessError`.
        """
        if self._running:
            try:
                async with asyncio.timeout(_CANCEL_SECONDS):
                    await self._write(DatabaseWorkerCancel(cancel_request_id=request_id).model_dump_json())
            except TimeoutError as error:
                self._running = False
                self._fail_pending()
                raise WorkerProcessError("Database worker cancellation timed out") from error

    async def close(self) -> None:
        """Stop this container, fail pending requests without replay, and clean up under `complete_cleanup`.

        Concurrent callers share one close task; if an earlier close failed, a
        later call retries cleanup.
        """
        self._running = False
        self._closed = True
        self._fail_pending()
        if self._close_task is None or (
            self._close_task.done() and (self._close_task.cancelled() or self._close_task.exception() is not None)
        ):
            self._close_task = asyncio.create_task(self._close())
        await complete_cleanup(self._close_task)

    async def _close(self) -> None:
        try:
            reader, self._reader = self._reader, None
            if reader is not None:
                reader.cancel()
                try:
                    await reader
                except asyncio.CancelledError:
                    pass
        finally:
            self._stream = None
            self._buffer.clear()
            if self._lifecycle is not None:
                await self._lifecycle.close()

    def _read_password(self) -> str:
        raw_path = self._root / self._resource.password_file
        if raw_path.is_symlink():
            raise WorkerProcessError("Database reader secret is unavailable")
        try:
            password_path = raw_path.resolve(strict=True)
            password = password_path.read_text(encoding="utf-8").strip()
        except OSError as error:
            raise WorkerProcessError("Database reader secret is unavailable") from error
        if not password:
            raise WorkerProcessError("Database reader secret is empty")
        return password

    def _build_container_config(self) -> tuple[dict[str, Any], str | None]:
        if self._resource.ca_cert_file is None:
            return docker_database_worker_config(self._resource, image=self._image, limits=self._limits), None
        raw_ca_path = self._root / self._resource.ca_cert_file
        try:
            config = docker_database_worker_config(
                self._resource,
                image=self._image,
                limits=self._limits,
                ca_cert_host_path=raw_ca_path,
            )
            ssl.create_default_context(cafile=str(raw_ca_path.resolve(strict=True)))
        except (OSError, ValueError) as error:
            raise WorkerProcessError("Database CA certificate is unavailable") from error
        return config, CONTAINER_CA_CERT_PATH

    async def _cancel_request(self, request_id: str) -> None:
        """Bound cancellation delivery while preserving the caller's timeout or cancellation."""
        try:
            await self.cancel(request_id)
        except WorkerProcessError:
            _LOGGER.warning("Could not send database request cancellation", exc_info=True)

    async def _read_responses(self) -> None:
        try:
            while self._running:
                line = await self._read_line()
                if not line:
                    break
                response = DatabaseWorkerResponse.model_validate_json(line)
                future = self._pending.get(response.request_id)
                if future is not None and not future.done():
                    future.set_result(response)
        except Exception:
            pass
        finally:
            self._running = False
            self._fail_pending()

    async def _write(self, payload: str, *, startup: bool = False) -> None:
        """Serialize writes and allow only the initial handshake before readiness."""
        async with self._write_lock:
            if self._closed:
                raise WorkerProcessError("Database worker is closed")
            if not startup and not self._running:
                raise WorkerProcessError("Database worker is unavailable")
            if self._stream is None:
                raise WorkerProcessError("Database worker has no input stream")
            try:
                await self._stream.write_in(payload.encode("utf-8") + b"\n")
            except Exception as error:
                self._running = False
                self._fail_pending()
                raise WorkerProcessError("Database worker communication failed") from error

    async def _read_line(self) -> bytes:
        stream = self._stream
        if stream is None:
            raise WorkerProcessError("Database worker has no output stream")
        while True:
            newline = self._buffer.find(b"\n")
            line_size = newline + 1 if newline >= 0 else len(self._buffer)
            if line_size > self._response_limit:
                raise WorkerProcessError("Database worker response exceeds its limit")
            if newline >= 0:
                line = bytes(self._buffer[: newline + 1])
                del self._buffer[: newline + 1]
                return line
            message = await stream.read_out()
            if message is None:
                return b""
            if message.stream == DOCKER_STDOUT_STREAM:
                self._buffer.extend(message.data)

    def _fail_pending(self) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(WorkerProcessError("Database worker stopped"))
