"""Exercise a reusable child-process session over generated Parquet data."""

import asyncio
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest

from slack_parquet_viewer.data.parquet_query import InvalidColumnError
from slack_parquet_viewer.data.row_display import MAX_DISPLAY_COLUMNS
from slack_parquet_viewer.demo.fixture import write_example_parquet
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.string_filter import TooManyValues, ValueChoices, ValuesFilter, ValuesTooLong
from slack_parquet_viewer.worker import runner
from slack_parquet_viewer.worker.protocol import MAX_RESPONSE_BYTES
from slack_parquet_viewer.worker.runner import (
    MAX_TIMEOUT_SECONDS,
    RowWorkerSession,
    WorkerOutputTooLargeError,
    WorkerProcessError,
    WorkerTimeoutError,
)
from slack_parquet_viewer.worker.windows_job import WindowsWorkerJob


def test_session_reuses_a_child_for_multiple_blocks(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    filtered = RowRequest(
        start_row=0,
        end_row=2,
        sorts=(SortKey(column="amount", direction="desc"),),
        filters={"status": ValuesFilter(kind="values", values=("active",))},
    )

    async def exercise() -> None:
        async with RowWorkerSession(path, tie_break_column="id", timeout_seconds=MAX_TIMEOUT_SECONDS) as session:
            child_pid = session.process_id
            child = session._process
            scratch = session._scratch_path
            assert scratch is not None and scratch.is_dir()
            if sys.platform == "win32":
                assert session._job is not None
            schema = await session.fetch_schema()
            assert [column.name for column in schema.columns] == ["id", "status", "amount", "created_at", "note"]
            assert await session.fetch_values("status") == ValueChoices(values=("active", "complete", "pending", None))
            assert await session.fetch_values("note") == TooManyValues()
            first, second = await asyncio.gather(
                session.fetch_rows(filtered),
                session.fetch_rows(RowRequest(start_row=2, end_row=4)),
            )
            assert child_pid is not None
            assert session.process_id == child_pid
            assert [row[0] for row in first.rows] == [400, 397]
            assert [row[0] for row in second.rows] == [3, 4]
            (scratch / "nested").mkdir()
            (scratch / "nested" / "spill.tmp").write_text("temporary", encoding="utf-8")
        assert not session.is_running
        assert child is not None and child.returncode == 0
        assert not scratch.exists()

    asyncio.run(exercise())


def test_session_timeout_reaps_its_child(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        async with RowWorkerSession(path, tie_break_column="id") as session:
            child = session._process
            scratch = session._scratch_path
            assert scratch is not None and scratch.is_dir()
            with pytest.raises(WorkerTimeoutError):
                await session.fetch_rows(RowRequest(start_row=0, end_row=1), timeout_seconds=1e-6)
            assert not session.is_running
            assert child is not None and child.returncode is not None
            assert not scratch.exists()
            with pytest.raises(WorkerProcessError, match="not running"):
                await session.fetch_rows(RowRequest(start_row=0, end_row=1))

    asyncio.run(exercise())


def test_timeout_includes_waiting_for_the_session_lock(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        async with RowWorkerSession(path, tie_break_column="id") as session:
            async with session._lock:
                with pytest.raises(WorkerTimeoutError, match="waited too long"):
                    await session.fetch_rows(RowRequest(start_row=0, end_row=1), timeout_seconds=0.01)
            assert session.is_running
            block = await session.fetch_rows(RowRequest(start_row=0, end_row=1))
            assert block.rows[0][0] == 1

    asyncio.run(exercise())


def test_cancelled_close_kills_its_child() -> None:
    async def exercise() -> None:
        session = RowWorkerSession(Path("unused.parquet"), tie_break_column="id")
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-B",
            "-c",
            "import time; time.sleep(10)",
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        session._process = process
        try:
            closing = asyncio.create_task(session.close())
            await asyncio.sleep(0.02)
            closing.cancel()
            with pytest.raises(asyncio.CancelledError):
                await closing
            assert process.returncode is not None
            assert not session.is_running
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()

    asyncio.run(exercise())


def test_large_text_is_truncated_before_the_worker_response(tmp_path: Path) -> None:
    path = tmp_path / "large-row.parquet"
    writer = duckdb.connect(":memory:")
    try:
        writer.sql(f"SELECT 1 AS id, repeat('x', {MAX_RESPONSE_BYTES}) AS note").write_parquet(str(path))
    finally:
        writer.close()

    async def exercise() -> None:
        async with RowWorkerSession(path, tie_break_column="id", timeout_seconds=30) as session:
            block = await session.fetch_rows(RowRequest(start_row=0, end_row=1))
            assert block.rows[0][1] == "x" * 1024 + "…"
            assert await session.fetch_values("note") == ValuesTooLong()
            assert session.is_running
            empty = await session.fetch_rows(RowRequest(start_row=1, end_row=2))
            assert empty.rows == ()

    asyncio.run(exercise())


def test_worker_keeps_special_parquet_cells_serializable(tmp_path: Path) -> None:
    path = tmp_path / "special-values.parquet"
    writer = duckdb.connect(":memory:")
    try:
        writer.sql(
            """SELECT 1 AS id, unhex('00FF') AS payload,
                      '550e8400-e29b-41d4-a716-446655440000'::UUID AS token,
                      'NaN'::DOUBLE AS reading,
                      9007199254740993::BIGINT AS large_id,
                      [1, 2] AS details"""
        ).write_parquet(str(path))
    finally:
        writer.close()

    async def exercise() -> None:
        async with RowWorkerSession(path, tie_break_column="id") as session:
            block = await session.fetch_rows(RowRequest(start_row=0, end_row=1))
            assert block.rows == (
                (
                    1,
                    "[binary: 2 bytes]",
                    "550e8400-e29b-41d4-a716-446655440000",
                    "NaN",
                    "9007199254740993",
                    "[1, 2]",
                ),
            )
            assert session.is_running

    asyncio.run(exercise())


def test_worker_rejects_a_schema_too_wide_to_bound(tmp_path: Path) -> None:
    path = tmp_path / "wide.parquet"
    columns = ", ".join(f"{index} AS col_{index}" for index in range(MAX_DISPLAY_COLUMNS + 1))
    writer = duckdb.connect(":memory:")
    try:
        writer.sql(f"SELECT {columns}").write_parquet(str(path))
    finally:
        writer.close()

    async def exercise() -> None:
        async with RowWorkerSession(path, tie_break_column="col_0") as session:
            with pytest.raises(WorkerOutputTooLargeError):
                await session.fetch_schema()
            with pytest.raises(WorkerOutputTooLargeError):
                await session.fetch_rows(RowRequest(start_row=0, end_row=1))
            assert session.is_running

    asyncio.run(exercise())


def test_invalid_columns_do_not_close_the_session(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    bad_sort = RowRequest(start_row=0, end_row=1, sorts=(SortKey(column="missing", direction="asc"),))
    bad_filter = RowRequest(
        start_row=0,
        end_row=1,
        filters={"missing": ValuesFilter(kind="values", values=("active",))},
    )

    async def exercise() -> None:
        async with RowWorkerSession(path, tie_break_column="id") as session:
            child_pid = session.process_id
            for request in (bad_sort, bad_filter):
                with pytest.raises(InvalidColumnError, match="Unknown or incompatible requested column"):
                    await session.fetch_rows(request)
                assert session.is_running
                assert session.process_id == child_pid
            for column in ("missing", "amount"):
                with pytest.raises(InvalidColumnError, match="Unknown or incompatible requested column"):
                    await session.fetch_values(column)
                assert session.is_running
                assert session.process_id == child_pid
            block = await session.fetch_rows(RowRequest(start_row=0, end_row=1))
            assert block.rows[0][0] == 1

    asyncio.run(exercise())


def test_worker_environment_excludes_slack_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SLACK_BOT_TOKEN", "test-token")
    assert "SLACK_BOT_TOKEN" not in runner._worker_environment()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Objects require Windows")
def test_windows_job_rejects_memory_above_its_limit() -> None:
    code = (
        "import sys\n"
        "sys.stdin.readline()\n"
        "try:\n"
        "    bytearray(256 * 1024 * 1024)\n"
        "except MemoryError:\n"
        "    print('limited', flush=True)\n"
        "else:\n"
        "    print('unlimited', flush=True)\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-I", "-B", "-c", code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    job: WindowsWorkerJob | None = None
    try:
        job = WindowsWorkerJob(memory_limit_bytes=128 * 1024 * 1024)  # 128 MiB for the test process.
        job.attach(process.pid)
        stdout, stderr = process.communicate(input=b"go\n", timeout=10)
        assert process.returncode == 0, stderr.decode(errors="replace")
        assert stdout.splitlines() == [b"limited"]
    finally:
        try:
            if job is not None:
                job.close()
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)


@pytest.mark.parametrize("timeout_seconds", [0.0, -1.0, float("nan"), float("inf"), MAX_TIMEOUT_SECONDS + 1])
def test_worker_rejects_timeouts_outside_the_allowed_range(timeout_seconds: float) -> None:
    with pytest.raises(ValueError, match="at most 600 seconds"):
        RowWorkerSession(Path("unused.parquet"), tie_break_column="id", timeout_seconds=timeout_seconds)
