"""Check one-time export links across viewer launches and query results."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from rowside.domain.export_download import (
    ExportDownloadCapacityError,
    ExportDownloadTickets,
    ExportSupersededError,
    ExportTooLargeError,
    InvalidExportDownloadError,
)


def test_export_download_is_single_use_and_format_bound() -> None:
    downloads = ExportDownloadTickets()
    downloads.activate_result("launch-a", "a" * 32)
    ticket = asyncio.run(downloads.prepare("launch-a", "a" * 32, "parquet", lambda: _content(b"PAR1\x00")))

    with pytest.raises(InvalidExportDownloadError):
        downloads.consume(ticket, format="csv")
    assert downloads.consume(ticket, format="parquet") == ("a" * 32, b"PAR1\x00")
    with pytest.raises(InvalidExportDownloadError):
        downloads.consume(ticket, format="parquet")


def test_export_download_expires_and_frees_capacity() -> None:
    now = [0.0]
    downloads = ExportDownloadTickets(ttl_seconds=2, max_pending=1, clock=lambda: now[0])
    downloads.activate_result("launch-a", "a" * 32)
    downloads.activate_result("launch-b", "b" * 32)
    expired = asyncio.run(downloads.prepare("launch-a", "a" * 32, "csv", lambda: _content(b"first")))
    with pytest.raises(ExportDownloadCapacityError):
        asyncio.run(downloads.prepare("launch-b", "b" * 32, "parquet", lambda: _content(b"second")))

    now[0] = 2.0
    fresh = asyncio.run(downloads.prepare("launch-b", "b" * 32, "parquet", lambda: _content(b"second")))
    with pytest.raises(InvalidExportDownloadError):
        downloads.consume(expired, format="csv")
    assert downloads.consume(fresh, format="parquet") == ("b" * 32, b"second")


def test_independent_viewer_launches_keep_each_others_links() -> None:
    downloads = ExportDownloadTickets()
    downloads.activate_result("first-tab", "a" * 32)
    downloads.activate_result("second-tab", "b" * 32)
    first = asyncio.run(downloads.prepare("first-tab", "a" * 32, "csv", lambda: _content(b"first")))
    second = asyncio.run(downloads.prepare("second-tab", "b" * 32, "parquet", lambda: _content(b"second")))

    downloads.activate_result("second-tab", "c" * 32)
    with pytest.raises(InvalidExportDownloadError):
        downloads.consume(second, format="parquet")
    assert downloads.consume(first, format="csv") == ("a" * 32, b"first")


def test_delayed_old_export_cannot_revoke_new_result_link() -> None:
    downloads = ExportDownloadTickets()
    downloads.activate_result("launch", "a" * 32)

    async def exercise() -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_old_export() -> bytes:
            started.set()
            await release.wait()
            return b"old"

        old_task = asyncio.create_task(downloads.prepare("launch", "a" * 32, "csv", slow_old_export))
        await started.wait()
        downloads.activate_result("launch", "b" * 32)
        new_link = await downloads.prepare("launch", "b" * 32, "csv", lambda: _content(b"new"))

        with pytest.raises(ExportSupersededError):
            await downloads.prepare("launch", "a" * 32, "csv", lambda: _content(b"late"))
        release.set()
        with pytest.raises(ExportSupersededError):
            await old_task
        assert downloads.consume(new_link, format="csv") == ("b" * 32, b"new")

    asyncio.run(exercise())


def test_new_format_supersedes_an_in_flight_export_for_the_same_result() -> None:
    downloads = ExportDownloadTickets()
    downloads.activate_result("launch", "a" * 32)

    async def exercise() -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_csv() -> bytes:
            started.set()
            await release.wait()
            return b"csv"

        old_task = asyncio.create_task(downloads.prepare("launch", "a" * 32, "csv", slow_csv))
        await started.wait()
        latest = await downloads.prepare("launch", "a" * 32, "parquet", lambda: _content(b"PAR1"))
        release.set()
        with pytest.raises(ExportSupersededError):
            await old_task
        assert downloads.consume(latest, format="parquet") == ("a" * 32, b"PAR1")

    asyncio.run(exercise())


def test_download_store_enforces_file_and_total_memory_limits() -> None:
    downloads = ExportDownloadTickets(max_export_bytes=5, max_pending_bytes=7)
    downloads.activate_result("a", "a" * 32)
    downloads.activate_result("b", "b" * 32)
    with pytest.raises(ExportTooLargeError):
        asyncio.run(downloads.prepare("a", "a" * 32, "csv", lambda: _content(b"123456")))
    first = asyncio.run(downloads.prepare("a", "a" * 32, "csv", lambda: _content(b"12345")))
    with pytest.raises(ExportDownloadCapacityError):
        asyncio.run(downloads.prepare("b", "b" * 32, "csv", lambda: _content(b"123")))
    assert downloads.consume(first, format="csv") == ("a" * 32, b"12345")


def test_in_flight_export_reserves_pending_memory() -> None:
    downloads = ExportDownloadTickets(max_export_bytes=5, max_pending_bytes=7)
    downloads.activate_result("a", "a" * 32)
    downloads.activate_result("b", "b" * 32)

    async def exercise() -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow() -> bytes:
            started.set()
            await release.wait()
            return b"123"

        first = asyncio.create_task(downloads.prepare("a", "a" * 32, "csv", slow))
        await started.wait()
        with pytest.raises(ExportDownloadCapacityError):
            await downloads.prepare("b", "b" * 32, "csv", lambda: _content(b"other"))
        release.set()
        ready = await first
        assert downloads.consume(ready, format="csv") == ("a" * 32, b"123")
        next_ready = await downloads.prepare("b", "b" * 32, "csv", lambda: _content(b"other"))
        assert downloads.consume(next_ready, format="csv") == ("b" * 32, b"other")

    asyncio.run(exercise())


def test_cancelled_export_releases_its_slot_and_memory() -> None:
    downloads = ExportDownloadTickets(max_pending=1, max_export_bytes=5, max_pending_bytes=5)
    downloads.activate_result("a", "a" * 32)
    downloads.activate_result("b", "b" * 32)

    async def exercise() -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def blocked() -> bytes:
            started.set()
            await release.wait()
            return b"first"

        pending = asyncio.create_task(downloads.prepare("a", "a" * 32, "csv", blocked))
        await started.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        ticket = await downloads.prepare("b", "b" * 32, "csv", lambda: _content(b"next"))
        assert downloads.consume(ticket, format="csv") == ("b" * 32, b"next")

    asyncio.run(exercise())


def test_failed_export_releases_reserved_capacity_for_another_owner() -> None:
    downloads = ExportDownloadTickets(max_pending=1, max_export_bytes=5, max_pending_bytes=5)
    downloads.activate_result("first", "a" * 32)
    downloads.activate_result("second", "b" * 32)

    async def fail() -> bytes:
        raise OSError("export failed")

    with pytest.raises(OSError, match="export failed"):
        asyncio.run(downloads.prepare("first", "a" * 32, "csv", fail))
    ticket = asyncio.run(downloads.prepare("second", "b" * 32, "csv", lambda: _content(b"next")))
    assert downloads.consume(ticket, format="csv") == ("b" * 32, b"next")


def test_simultaneous_downloads_can_consume_a_ticket_only_once() -> None:
    downloads = ExportDownloadTickets()
    downloads.activate_result("owner", "a" * 32)
    ticket = asyncio.run(downloads.prepare("owner", "a" * 32, "csv", lambda: _content(b"content")))
    ready = Barrier(2)

    def consume() -> tuple[str, bytes] | None:
        ready.wait(timeout=5)
        try:
            return downloads.consume(ticket, format="csv")
        except InvalidExportDownloadError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(consume)
        second = pool.submit(consume)
        results = [first.result(timeout=5), second.result(timeout=5)]
    assert results.count(("a" * 32, b"content")) == 1
    assert results.count(None) == 1


async def _content(value: bytes) -> bytes:
    return value
