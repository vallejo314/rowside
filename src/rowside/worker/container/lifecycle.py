"""Own Docker attachments and reconcile container creation with cleanup."""

import asyncio
import logging
from typing import Any

import aiodocker
from aiodocker.containers import DockerContainer
from aiodocker.exceptions import DockerError
from aiodocker.stream import Stream

from rowside.worker.errors import WorkerProcessError

_DOCKER_CONTROL_TIMEOUT_SECONDS = 5.0
_CREATE_SETTLE_TIMEOUT_SECONDS = 5.0
_LATE_REMOVAL_ATTEMPTS = 3
_REMOVAL_RETRY_SECONDS = 0.1
_LOGGER = logging.getLogger(__name__)
_BACKGROUND_CLEANUPS: set[asyncio.Task[None]] = set()


class ContainerLifecycle:
    """Own one container's Docker client, attachment, and removal tasks.

    Callers handle protocol handshakes and must close this object after startup
    failure or normal use. Cleanup can be retried after a Docker failure.
    """

    def __init__(self, name: str, config: dict[str, Any]) -> None:
        """Record the owned container name and validated Docker configuration without opening a client."""
        self.name = name
        self._config = config
        self._docker: aiodocker.Docker | None = None
        self._stream: Stream | None = None
        self._create_task: asyncio.Task[DockerContainer] | None = None
        self._cleanup_task: asyncio.Task[None] | None = None
        self._late_cleanup_task: asyncio.Task[None] | None = None
        self._late_cleanup_scheduled = False
        self._closed = False

    def connect(self) -> aiodocker.Docker:
        """Return the owned client for preflight checks before creating the container."""
        if self._closed:
            raise WorkerProcessError("Container lifecycle is closed")
        if self._docker is None:
            self._docker = aiodocker.Docker()
        return self._docker

    async def start(self) -> Stream:
        """Create and attach one container, then start it before the protocol handshake."""
        if self._create_task is not None or self._closed:
            raise WorkerProcessError("Container lifecycle cannot be restarted")
        docker = self.connect()
        self._create_task = asyncio.create_task(docker.containers.create(self._config, name=self.name))
        container = await asyncio.shield(self._create_task)
        if self._closed:
            raise WorkerProcessError("Container lifecycle closed during startup")
        self._stream = container.attach(stdin=True, stdout=True, stderr=False)
        await self._stream.__aenter__()
        if self._closed:
            raise WorkerProcessError("Container lifecycle closed during startup")
        await container.start()
        if self._closed:
            raise WorkerProcessError("Container lifecycle closed during startup")
        return self._stream

    async def close(self) -> None:
        """Finish one cleanup attempt despite repeated caller cancellation."""
        self._closed = True
        if self._cleanup_task is None or (
            self._cleanup_task.done() and (self._cleanup_task.cancelled() or self._cleanup_task.exception() is not None)
        ):
            self._cleanup_task = asyncio.create_task(self._cleanup())
        try:
            await complete_cleanup(self._cleanup_task)
        except WorkerProcessError:
            raise
        except Exception as error:
            raise WorkerProcessError("Could not close worker resources") from error

    async def _cleanup(self) -> None:
        try:
            if self._create_task is not None:
                try:
                    async with asyncio.timeout(_CREATE_SETTLE_TIMEOUT_SECONDS):
                        await asyncio.shield(self._create_task)
                except TimeoutError:
                    if not self._late_cleanup_scheduled:
                        self._late_cleanup_scheduled = True
                        self._create_task.add_done_callback(self._schedule_late_cleanup)
                        self._create_task.cancel()
                    await self._remove_container()
                    return
                except (asyncio.CancelledError, Exception):
                    pass
            try:
                stream, self._stream = self._stream, None
                if stream is not None:
                    await stream.close()
            finally:
                if self._create_task is not None:
                    await self._remove_container()
        finally:
            if self._docker is not None:
                await self._docker.close()
                self._docker = None

    def _schedule_late_cleanup(self, create_task: asyncio.Task[DockerContainer]) -> None:
        self._late_cleanup_task = asyncio.create_task(self._finish_late_create(create_task))
        # A failed startup caller can discard the session while reconciliation continues.
        _BACKGROUND_CLEANUPS.add(self._late_cleanup_task)
        self._late_cleanup_task.add_done_callback(_BACKGROUND_CLEANUPS.discard)

    async def _finish_late_create(self, create_task: asyncio.Task[DockerContainer]) -> None:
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
                    _LOGGER.exception("Could not remove late worker container %s", self.name)
                    return
            await asyncio.sleep(0.2 * (attempt + 1))

    async def _remove_container(self) -> bool:
        """Use a fresh control client so removal can be retried after the attachment closes."""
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
                            await docker.containers.container(self.name).delete(force=True)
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
            try:
                await docker.close()
            except Exception as error:
                raise WorkerProcessError("Could not close Docker control client") from error


async def drain_background_cleanups() -> None:
    """Wait for this event loop's scheduled late removals during orderly shutdown."""
    loop = asyncio.get_running_loop()
    errors: list[Exception] = []
    while True:
        # Creation completion can have queued a reconciliation callback.
        await asyncio.sleep(0)
        pending = tuple(task for task in _BACKGROUND_CLEANUPS if task.get_loop() is loop)
        if not pending:
            break
        results = await asyncio.gather(*(asyncio.shield(task) for task in pending), return_exceptions=True)
        errors.extend(result for result in results if isinstance(result, Exception))
    if len(errors) == 1:
        raise errors[0]
    if errors:
        raise ExceptionGroup("Late worker cleanup failed", errors)


async def complete_cleanup(task: asyncio.Task[None]) -> None:
    """Wait for owned cleanup, then propagate caller cancellation or cleanup failure."""
    interrupted: asyncio.CancelledError | None = None
    while True:
        try:
            await asyncio.shield(task)
            break
        except asyncio.CancelledError as error:
            if task.cancelled():
                raise
            if interrupted is None:
                interrupted = error
    if interrupted is not None:
        raise interrupted
