"""Exercise database-worker lifecycle races with a controlled Docker transport."""

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from aiodocker.exceptions import DockerError
from aiodocker.stream import Message, Stream

import rowside.worker.db_container as db_container
from rowside.worker.container.runtime import DOCKER_STDOUT_STREAM
from rowside.worker.db_container import DatabaseContainerSession
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerResponse
from rowside.worker.errors import WorkerProcessError, WorkerTimeoutError
from tests.factories.db_resource import DatabaseResourceFactory


@dataclass
class _Harness:
    session: DatabaseContainerSession
    network: Mock
    containers: Mock
    container: Mock
    stream: Mock
    clients: list[Mock]
    messages: asyncio.Queue[Message | None]


@pytest.mark.parametrize("phase", ["network", "attach", "start", "handshake"])
def test_startup_cancellation_releases_acquired_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        entered = asyncio.Event()

        async def pause(*_args: object, **_kwargs: object) -> None:
            entered.set()
            await asyncio.Event().wait()

        operation = {
            "network": harness.network.show,
            "attach": harness.stream.__aenter__,
            "start": harness.container.start,
            "handshake": harness.stream.read_out,
        }[phase]
        operation.side_effect = pause
        starting = asyncio.create_task(harness.session.start())
        await asyncio.wait_for(entered.wait(), 1)
        starting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await starting

        assert not harness.session.is_running
        assert harness.clients
        for client in harness.clients:
            client.close.assert_awaited_once()
        if phase != "network":
            harness.stream.close.assert_awaited_once()
            harness.container.delete.assert_awaited_with(force=True)

    asyncio.run(exercise())


@pytest.mark.parametrize("concurrent", [False, True])
def test_close_releases_resources_only_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, concurrent: bool) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        await harness.session.start()
        if concurrent:
            await asyncio.gather(harness.session.close(), harness.session.close())
        else:
            await harness.session.close()
            await harness.session.close()

        harness.stream.close.assert_awaited_once()
        harness.container.delete.assert_awaited_once_with(force=True)
        for client in harness.clients:
            client.close.assert_awaited_once()

    asyncio.run(exercise())


def test_repeated_start_does_not_destroy_the_running_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        harness.containers.create.side_effect = [harness.container, DockerError(409, "name already exists")]
        await harness.session.start()
        try:
            with pytest.raises(WorkerProcessError):
                await harness.session.start()
            assert harness.session.is_running
            assert harness.containers.create.await_count == 1
            harness.container.delete.assert_not_awaited()
        finally:
            await harness.session.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("cancellations", [1, 2])
def test_cancelling_close_does_not_interrupt_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancellations: int
) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        await harness.session.start()
        entered = asyncio.Event()
        release = asyncio.Event()
        removed = asyncio.Event()

        async def remove(*, force: bool) -> None:
            assert force
            entered.set()
            await release.wait()
            removed.set()

        harness.container.delete.side_effect = remove
        closing = asyncio.create_task(harness.session.close())
        await asyncio.wait_for(entered.wait(), 1)
        for _ in range(cancellations):
            closing.cancel()
            await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await closing
        assert removed.is_set()
        for client in harness.clients:
            client.close.assert_awaited_once()

    asyncio.run(exercise())


def test_cancelled_start_settles_creation_before_removing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        entered = asyncio.Event()
        release = asyncio.Event()
        created = asyncio.Event()

        async def create(*_args: object, **_kwargs: object) -> Mock:
            entered.set()
            await release.wait()
            created.set()
            return harness.container

        harness.containers.create.side_effect = create
        starting = asyncio.create_task(harness.session.start())
        await asyncio.wait_for(entered.wait(), 1)
        starting.cancel()
        await asyncio.sleep(0)
        assert not starting.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await starting
        assert created.is_set()
        harness.container.delete.assert_awaited_once_with(force=True)
        harness.stream.write_in.assert_not_awaited()
        for client in harness.clients:
            client.close.assert_awaited_once()

    asyncio.run(exercise())


def test_removal_failure_can_be_retried_with_an_open_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        await harness.session.start()
        harness.container.delete.side_effect = [DockerError(500, "temporary failure"), None]
        with pytest.raises(WorkerProcessError):
            await harness.session.close()
        await harness.session.close()
        assert harness.container.delete.await_count == 2
        for client in harness.clients:
            client.close.assert_awaited_once()

    asyncio.run(exercise())


def test_request_deadline_includes_writing_to_stdin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        await harness.session.start()
        monkeypatch.setattr(db_container, "_REQUEST_SECONDS", 0.01)
        release = asyncio.Event()

        async def write(payload: bytes) -> None:
            if "cancel_request_id" not in json.loads(payload):
                await release.wait()

        harness.stream.write_in.side_effect = write
        try:
            with pytest.raises(WorkerTimeoutError):
                await asyncio.wait_for(harness.session.request(_request()), 0.3)
        finally:
            release.set()
            await harness.session.close()
        assert harness.session.active_count == 0

    asyncio.run(exercise())


@pytest.mark.parametrize("caller_cancelled", [False, True], ids=["deadline", "caller-cancel"])
def test_failed_cancel_send_does_not_replace_the_request_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caller_cancelled: bool
) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        await harness.session.start()
        sent = asyncio.Event()
        monkeypatch.setattr(db_container, "_REQUEST_SECONDS", 0.02)

        async def write(payload: bytes) -> None:
            if "cancel_request_id" in json.loads(payload):
                raise OSError("synthetic failed cancel write")
            sent.set()

        harness.stream.write_in.side_effect = write
        request = asyncio.create_task(harness.session.request(_request()))
        try:
            await asyncio.wait_for(sent.wait(), 1)
            if caller_cancelled:
                request.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request
            else:
                with pytest.raises(WorkerTimeoutError):
                    await request
            assert not harness.session.is_running
            assert harness.session.active_count == 0
        finally:
            await asyncio.gather(request, return_exceptions=True)
            await harness.session.close()

    asyncio.run(exercise())


def test_cancellation_delivery_has_a_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        await harness.session.start()
        monkeypatch.setattr(db_container, "_CANCEL_SECONDS", 0.01, raising=False)
        release = asyncio.Event()

        async def write(_payload: bytes) -> None:
            await release.wait()

        harness.stream.write_in.side_effect = write
        try:
            with pytest.raises(WorkerProcessError, match="cancellation"):
                await asyncio.wait_for(harness.session.cancel("a" * 32), 0.3)
            assert not harness.session.is_running
        finally:
            release.set()
            await harness.session.close()

    asyncio.run(exercise())


def test_failed_write_marks_the_shared_connection_unusable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        await harness.session.start()
        harness.stream.write_in.side_effect = OSError("synthetic closed pipe")
        try:
            with pytest.raises(WorkerProcessError, match="communication"):
                await harness.session.request(_request())
            assert not harness.session.is_running
            assert harness.session.active_count == 0
        finally:
            await harness.session.close()

    asyncio.run(exercise())


def test_duplicate_pending_ids_do_not_replace_the_first_waiter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        await harness.session.start()
        sent = asyncio.Event()

        async def write(_payload: bytes) -> None:
            sent.set()

        harness.stream.write_in.side_effect = write
        first = asyncio.create_task(harness.session.request(_request()))
        try:
            await asyncio.wait_for(sent.wait(), 1)
            with pytest.raises(WorkerProcessError, match="already active"):
                await asyncio.wait_for(harness.session.request(_request()), 0.3)
            response = DatabaseWorkerResponse(request_id="a" * 32, result={"source": "first"})
            harness.messages.put_nowait(Message(DOCKER_STDOUT_STREAM, response.model_dump_json().encode() + b"\n"))
            assert await asyncio.wait_for(first, 1) == response
        finally:
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
            await harness.session.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("oversized_tail", [False, True])
def test_response_limit_applies_to_each_line_not_the_combined_chunk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, oversized_tail: bool
) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        harness.messages.get_nowait()
        tail = b"TOO-LONG\n" if oversized_tail else b"YES\n"
        harness.messages.put_nowait(Message(DOCKER_STDOUT_STREAM, b"OK\n" + tail))
        harness.session._stream = cast(Stream, harness.stream)
        monkeypatch.setattr(harness.session, "_response_limit", 4)

        assert await harness.session._read_line() == b"OK\n"
        if oversized_tail:
            with pytest.raises(WorkerProcessError, match="response exceeds"):
                await harness.session._read_line()
        else:
            assert await harness.session._read_line() == tail

    asyncio.run(exercise())


def test_attachment_close_failure_still_removes_container_and_closes_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        await harness.session.start()
        harness.stream.close.side_effect = OSError("synthetic attachment failure")
        with pytest.raises(WorkerProcessError, match="close worker resources"):
            await harness.session.close()
        harness.container.delete.assert_awaited_once_with(force=True)
        for client in harness.clients:
            client.close.assert_awaited_once()
        await harness.session.close()
        harness.stream.close.assert_awaited_once()

    asyncio.run(exercise())


def test_client_close_failure_can_be_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        await harness.session.start()
        attachment_client = harness.clients[0]
        attachment_client.close.side_effect = [OSError("synthetic client close failure"), None]
        with pytest.raises(WorkerProcessError, match="close worker resources"):
            await harness.session.close()
        await harness.session.close()
        assert attachment_client.close.await_count == 2
        for client in harness.clients[1:]:
            client.close.assert_awaited_once()

    asyncio.run(exercise())


@pytest.mark.parametrize("phase", ["create", "handshake"])
def test_close_during_startup_cannot_publish_a_running_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        entered, release = asyncio.Event(), asyncio.Event()

        async def create(*_args: object, **_kwargs: object) -> Mock:
            entered.set()
            await release.wait()
            return harness.container

        async def read() -> Message:
            entered.set()
            await release.wait()
            return Message(DOCKER_STDOUT_STREAM, b"READY\n")

        if phase == "create":
            harness.containers.create.side_effect = create
        else:
            harness.stream.read_out.side_effect = read
        starting = asyncio.create_task(harness.session.start())
        await asyncio.wait_for(entered.wait(), 1)
        closing = asyncio.create_task(harness.session.close())
        await asyncio.sleep(0)
        release.set()
        try:
            with pytest.raises(WorkerProcessError, match="closed"):
                await starting
            await closing
            assert not harness.session.is_running
        finally:
            await asyncio.gather(starting, closing, return_exceptions=True)
            await harness.session.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["write", "cancel-timeout"])
def test_queued_write_is_not_sent_after_the_session_becomes_unusable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    async def exercise() -> None:
        harness = _harness(tmp_path, monkeypatch)
        await harness.session.start()
        entered, release = asyncio.Event(), asyncio.Event()
        writes: list[str] = []
        monkeypatch.setattr(db_container, "_CANCEL_SECONDS", 0.01)

        async def write(payload: bytes) -> None:
            request_id = json.loads(payload)["request_id"]
            writes.append(request_id)
            if request_id == "a" * 32:
                entered.set()
                await release.wait()
                if failure == "write":
                    raise OSError("synthetic backpressure failure")

        harness.stream.write_in.side_effect = write
        first = asyncio.create_task(harness.session.request(_request()))
        await asyncio.wait_for(entered.wait(), 1)
        second = asyncio.create_task(harness.session.request(_request("b" * 32)))
        try:
            async with asyncio.timeout(1):
                while harness.session.active_count != 2:
                    await asyncio.sleep(0)
            if failure == "cancel-timeout":
                with pytest.raises(WorkerProcessError, match="cancellation timed out"):
                    await harness.session.cancel("a" * 32)
            release.set()
            results = await asyncio.gather(first, second, return_exceptions=True)
            assert all(isinstance(result, WorkerProcessError) for result in results)
            assert writes == ["a" * 32]
            assert harness.session.active_count == 0
        finally:
            release.set()
            first.cancel()
            second.cancel()
            await asyncio.gather(first, second, return_exceptions=True)
            await harness.session.close()

    asyncio.run(exercise())


def _request(request_id: str = "a" * 32) -> DatabaseWorkerRequest:
    return DatabaseWorkerRequest(request_id=request_id, owner="viewer", viewer_key="T123:U123", operation="metadata")


def _harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Harness:
    (tmp_path / "reader.secret").write_text("synthetic-password", encoding="utf-8")
    messages: asyncio.Queue[Message | None] = asyncio.Queue()
    messages.put_nowait(Message(DOCKER_STDOUT_STREAM, b"READY\n"))
    stream = Mock()
    stream.__aenter__ = AsyncMock(return_value=stream)
    stream.read_out = AsyncMock(side_effect=messages.get)
    stream.write_in = AsyncMock()
    stream.close = AsyncMock()
    container = Mock()
    container.attach.return_value = stream
    container.start = AsyncMock()
    container.delete = AsyncMock()
    containers = Mock()
    containers.create = AsyncMock(return_value=container)
    network = Mock()
    network.show = AsyncMock(
        return_value={
            "Internal": True,
            "EnableIPv6": False,
            "Options": {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"},
        }
    )
    clients: list[Mock] = []

    def docker() -> Mock:
        client = Mock()
        client.close = AsyncMock()

        async def delete(*, force: bool) -> None:
            assert client.close.await_count == 0, "Removal used a closed Docker client"
            await container.delete(force=force)

        client.containers.create = containers.create
        client.containers.container.return_value.delete = AsyncMock(side_effect=delete)
        client.networks.get = AsyncMock(return_value=network)
        clients.append(client)
        return client

    monkeypatch.setattr("rowside.worker.container.lifecycle.aiodocker.Docker", docker)
    resource = DatabaseResourceFactory.build(password_file=Path("reader.secret"))
    return _Harness(
        DatabaseContainerSession(resource, root=tmp_path), network, containers, container, stream, clients, messages
    )
