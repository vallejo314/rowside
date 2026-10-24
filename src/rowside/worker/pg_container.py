"""Keep one database worker attached and correlate concurrent responses."""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import aiodocker
from aiodocker.containers import DockerContainer
from aiodocker.exceptions import DockerError
from aiodocker.stream import Stream
from pydantic import SecretStr

from rowside.domain.db_resource import DatabaseResource
from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.container.runtime import (
    DEFAULT_PG_WORKER_IMAGE,
    DEFAULT_STARROCKS_WORKER_IMAGE,
    docker_database_worker_config,
)
from rowside.worker.errors import WorkerProcessError, WorkerTimeoutError
from rowside.worker.pg_protocol import PgWorkerCancel, PgWorkerRequest, PgWorkerResponse, PgWorkerStart

_STARTUP_SECONDS = 25
_REQUEST_SECONDS = 35


class DatabaseContainerSession:
    """Own a resource container whose stdout can answer requests out of order."""

    def __init__(
        self,
        resource: DatabaseResource,
        *,
        root: Path,
        image: str | None = None,
        limits: WorkerLimits | None = None,
    ) -> None:
        """Build a host-only container session for a registered source."""
        self._resource = resource
        self._root = root
        self._limits = limits if limits is not None else WorkerLimits()
        selected_image = image or (
            DEFAULT_PG_WORKER_IMAGE if resource.kind == "postgres" else DEFAULT_STARROCKS_WORKER_IMAGE
        )
        self._config = docker_database_worker_config(resource, image=selected_image, limits=self._limits)
        self._response_limit = self._limits.max_response_bytes + 1024
        self._name = f"rowside-{resource.kind}-{resource.id}-{uuid4().hex}"
        self._docker: aiodocker.Docker | None = None
        self._container: DockerContainer | None = None
        self._stream: Stream | None = None
        self._reader: asyncio.Task[None] | None = None
        self._write_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future[PgWorkerResponse]] = {}
        self._buffer = bytearray()
        self._running = False

    @property
    def is_running(self) -> bool:
        """Report whether the attached worker can accept requests."""
        return self._running

    @property
    def active_count(self) -> int:
        """Count requests awaiting a correlated response."""
        return len(self._pending)

    async def start(self) -> None:
        """Attach and send the assigned secret only over stdin after start."""
        try:
            password_path = (self._root / self._resource.password_file).resolve(strict=True)
            password = password_path.read_text(encoding="utf-8").strip()
        except OSError as error:
            raise WorkerProcessError("Database reader secret is unavailable") from error
        if not password:
            raise WorkerProcessError("Database reader secret is empty")
        start = PgWorkerStart(
            resource_id=self._resource.id,
            kind=self._resource.kind,
            host=self._resource.host,
            port=self._resource.port,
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
        try:
            async with asyncio.timeout(_STARTUP_SECONDS):
                self._docker = aiodocker.Docker()
                network = await (await self._docker.networks.get(self._resource.docker_network)).show()
                if not network.get("Internal") or network.get("EnableIPv6"):
                    raise WorkerProcessError("Database worker requires an internal Docker network")
                if self._resource.transport in {"isolated_local", "starrocks_demo"} and (
                    (network.get("Options") or {}).get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated"
                ):
                    raise WorkerProcessError("Local database network lacks an isolated gateway")
                self._container = await self._docker.containers.create(self._config, name=self._name)
                self._stream = self._container.attach(stdin=True, stdout=True, stderr=False)
                await self._stream.__aenter__()
                await self._container.start()
                await self._write(json.dumps(payload))
                if await self._read_line() != b"READY\n":
                    raise WorkerProcessError("Database worker did not start")
            self._running = True
            self._reader = asyncio.create_task(self._read_responses())
        except Exception as error:
            await self.close()
            if isinstance(error, WorkerProcessError):
                raise
            raise WorkerProcessError("Could not start database worker") from error

    async def request(self, request: PgWorkerRequest) -> PgWorkerResponse:
        """Wait for this request's response without serializing other callers."""
        if not self._running:
            raise WorkerProcessError("Database worker is unavailable")
        loop = asyncio.get_running_loop()
        future: asyncio.Future[PgWorkerResponse] = loop.create_future()
        self._pending[request.request_id] = future
        try:
            await self._write(request.model_dump_json())
            timeout = self._limits.export_timeout_seconds + 5 if request.operation == "export" else _REQUEST_SECONDS
            async with asyncio.timeout(timeout):
                return await asyncio.shield(future)
        except TimeoutError as error:
            await self.cancel(request.request_id)
            raise WorkerTimeoutError("Database worker request exceeded its deadline") from error
        except asyncio.CancelledError:
            await asyncio.shield(self.cancel(request.request_id))
            raise
        finally:
            self._pending.pop(request.request_id, None)

    async def cancel(self, request_id: str) -> None:
        """Send a targeted cancellation while keeping other leases alive."""
        if self._running:
            await self._write(PgWorkerCancel(cancel_request_id=request_id).model_dump_json())

    async def close(self) -> None:
        """Stop this container and fail its pending requests without replay."""
        self._running = False
        if self._reader is not None:
            self._reader.cancel()
            try:
                await self._reader
            except asyncio.CancelledError:
                pass
        self._fail_pending()
        try:
            if self._stream is not None:
                await self._stream.close()
        finally:
            if self._docker is not None:
                try:
                    await self._docker.containers.container(self._name).delete(force=True)
                except DockerError as error:
                    if error.status != 404:
                        raise WorkerProcessError("Could not remove database worker") from error
                finally:
                    await self._docker.close()

    async def _read_responses(self) -> None:
        try:
            while self._running:
                line = await self._read_line()
                if not line:
                    break
                response = PgWorkerResponse.model_validate_json(line)
                future = self._pending.get(response.request_id)
                if future is not None and not future.done():
                    future.set_result(response)
        except Exception:
            pass
        finally:
            self._running = False
            self._fail_pending()

    async def _write(self, payload: str) -> None:
        async with self._write_lock:
            if self._stream is None:
                raise WorkerProcessError("Database worker has no input stream")
            try:
                await self._stream.write_in(payload.encode("utf-8") + b"\n")
            except Exception as error:
                raise WorkerProcessError("Database worker communication failed") from error

    async def _read_line(self) -> bytes:
        if self._stream is None:
            raise WorkerProcessError("Database worker has no output stream")
        while b"\n" not in self._buffer:
            message = await self._stream.read_out()
            if message is None:
                return b""
            if message.stream == 1:
                self._buffer.extend(message.data)
            if len(self._buffer) > self._response_limit:
                raise WorkerProcessError("Database worker response exceeds its limit")
        line, _, remaining = self._buffer.partition(b"\n")
        self._buffer = bytearray(remaining)
        return bytes(line) + b"\n"

    def _fail_pending(self) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(WorkerProcessError("Database worker stopped"))


PgContainerSession = DatabaseContainerSession
