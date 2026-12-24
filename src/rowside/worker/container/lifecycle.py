"""Async Docker container lifecycle management and late-cleanup draining.

Defines `ContainerLifecycle` and `drain_background_cleanups`. Owns one worker
container's `aiodocker.Docker` client, attach stream, creation task, and forced
removal, reconciling slow `containers.create` calls so failed or cancelled
startups don't leak containers.
"""

import asyncio
import logging
from typing import Any

import aiodocker
from aiodocker.containers import DockerContainer
from aiodocker.exceptions import DockerError
from aiodocker.stream import Stream

from rowside.async_cleanup import complete_cleanup
from rowside.worker.errors import WorkerProcessError

_DOCKER_CONTROL_TIMEOUT_SECONDS = 5.0
_CREATE_SETTLE_TIMEOUT_SECONDS = 5.0
_LATE_REMOVAL_ATTEMPTS = 3
_REMOVAL_RETRY_SECONDS = 0.1
_LOGGER = logging.getLogger(__name__)
_BACKGROUND_CLEANUPS: set[asyncio.Task[None]] = set()


class ContainerLifecycle:
    """Manage one worker container's Docker client, attach stream, and removal.

    `start` is single-use (raises `WorkerProcessError` if already started or
    closed). Callers run protocol handshakes over the returned stream and must
    call `close` after startup failures or normal use; `close` can be retried
    if Docker removal fails.
    """

    def __init__(self, name: str, config: dict[str, Any]) -> None:
        """Store the container name and Docker payload without opening a Docker client."""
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
        """Open or return the owned Docker client for preflight checks before `start`.

        Raises `WorkerProcessError` once `close` has started.
        """
        if self._closed:
            raise WorkerProcessError("Container lifecycle is closed")
        if self._docker is None:
            self._docker = aiodocker.Docker()
        return self._docker

    async def start(self) -> Stream:
        """Create the container, attach `stdin`/`stdout` (no `stderr`), and start it.

        Raises `WorkerProcessError` if already started or closed before or
        during startup.
        """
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
        """Close the stream, force-remove the container, and close the Docker client.

        Concurrent callers share one cleanup task shielded by
        `complete_cleanup` (retrying if an earlier attempt failed). If
        container creation doesn't settle within 5 seconds, it cancels creation
        and schedules a background late-removal task tracked by
        `drain_background_cleanups`.

        Force removal runs with a 5-second timeout on a fresh Docker control
        client, treating HTTP 404 as already removed and polling HTTP 409
        "removal already in progress". Raises `WorkerProcessError` if cleanup
        fails.
        """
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
    """Wait for all scheduled late-removal tasks on the current event loop.

    Yields once per iteration so done callbacks from settling create tasks can
    register before exiting. Raises the single error or an `ExceptionGroup` if
    any late cleanup task raised an unhandled `Exception`.
    """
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
