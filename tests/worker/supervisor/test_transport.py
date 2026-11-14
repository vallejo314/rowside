"""Exercise streaming, deadlines, and connection rules shared by both clients."""

import asyncio
from collections.abc import AsyncIterator

import httpx2
import pytest

from rowside.hosted.db_client import DatabaseSupervisorClient
from rowside.worker.errors import WorkerOutputTooLargeError, WorkerTimeoutError
from rowside.worker.supervisor.client import SupervisorHttpClient
from rowside.worker.supervisor.transport import SupervisorTransport


class _Stream(httpx2.AsyncByteStream):
    def __init__(self, chunks: tuple[bytes, ...], *, stall: bool = False) -> None:
        self.chunks = chunks
        self.stall = stall
        self.closed = False
        self.yielded = 0
        self.waiting = asyncio.Event()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            self.yielded += 1
            yield chunk
        if self.stall:
            self.waiting.set()
            await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("oversized", [False, True])
def test_response_limit_closes_stream_and_stops_reading(oversized: bool) -> None:
    async def exercise() -> None:
        stream = _Stream((b"1234", b"5", b"unread") if oversized else (b"12", b"34"))
        transport = SupervisorTransport(
            "http://127.0.0.1:8010",
            api_token="t" * 32,
            transport=httpx2.MockTransport(lambda _request: httpx2.Response(200, stream=stream)),
        )
        try:
            if oversized:
                with pytest.raises(WorkerOutputTooLargeError):
                    await transport.send("GET", "/test", timeout_seconds=1, max_response_bytes=4)
            else:
                response = await transport.send("GET", "/test", timeout_seconds=1, max_response_bytes=4)
                assert response.status_code == 200
                assert response.body == b"1234"
            assert stream.closed
            assert stream.yielded == 2
        finally:
            await transport.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("cancel", [False, True], ids=["deadline", "caller-cancel"])
def test_partial_response_is_closed_when_interrupted(cancel: bool) -> None:
    async def exercise() -> None:
        stream = _Stream((b"partial",), stall=True)
        transport = SupervisorTransport(
            "http://127.0.0.1:8010",
            api_token="t" * 32,
            transport=httpx2.MockTransport(lambda _request: httpx2.Response(200, stream=stream)),
        )
        task = asyncio.create_task(
            transport.send("GET", "/test", timeout_seconds=1 if cancel else 0.05, max_response_bytes=32)
        )
        try:
            await asyncio.wait_for(stream.waiting.wait(), 1)
            if cancel:
                task.cancel()
            with pytest.raises(asyncio.CancelledError if cancel else WorkerTimeoutError):
                await asyncio.wait_for(task, 1)
            assert stream.closed
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await transport.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("client_type", [SupervisorHttpClient, DatabaseSupervisorClient])
@pytest.mark.parametrize(
    "url",
    [
        "http://remote.example:8010",
        "https://127.0.0.1:8010",
        "http://127.0.0.1:8010/path",
        "http://user:secret@127.0.0.1:8010",
        "http://127.0.0.1:8010?secret=value",
        "http://127.0.0.1:8010#fragment",
        "http://127.0.0.1",
        "http://127.0.0.1:bad",
    ],
)
def test_clients_share_loopback_origin_rules(
    client_type: type[SupervisorHttpClient] | type[DatabaseSupervisorClient], url: str
) -> None:
    with pytest.raises(ValueError, match="loopback"):
        client_type(url, api_token="s" * 32)


@pytest.mark.parametrize("client_type", [SupervisorHttpClient, DatabaseSupervisorClient])
@pytest.mark.parametrize("token", ["short", "\xe9" * 32, "s" * 32 + "\r\n", "s" * 32 + " "])
def test_clients_reject_unusable_header_tokens(
    client_type: type[SupervisorHttpClient] | type[DatabaseSupervisorClient], token: str
) -> None:
    with pytest.raises(ValueError, match="token"):
        client_type("http://127.0.0.1:8010", api_token=token)


def test_redirect_never_contacts_the_location() -> None:
    async def exercise() -> None:
        seen: list[tuple[str, str | None]] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            seen.append((str(request.url), request.headers.get("Authorization")))
            return httpx2.Response(307, headers={"Location": "http://remote.example/private"})

        transport = SupervisorTransport(
            "http://127.0.0.1:8010", api_token="s" * 32, transport=httpx2.MockTransport(respond)
        )
        try:
            response = await transport.send("GET", "/test", timeout_seconds=1, max_response_bytes=32)
            assert response.status_code == 307
            assert response.body == b""
            assert seen == [("http://127.0.0.1:8010/test", f"Bearer {'s' * 32}")]
        finally:
            await transport.aclose()

    asyncio.run(exercise())
