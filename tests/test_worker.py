"""Exercise a reusable child-process session over generated Parquet data."""

import asyncio
from pathlib import Path

import duckdb
import pytest

from slack_parquet_viewer.demo.fixture import write_example_parquet
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.string_filter import ValuesFilter
from slack_parquet_viewer.worker import runner
from slack_parquet_viewer.worker.protocol import MAX_RESPONSE_BYTES
from slack_parquet_viewer.worker.runner import (
    MAX_TIMEOUT_SECONDS,
    RowWorkerSession,
    WorkerOutputTooLargeError,
    WorkerProcessError,
    WorkerTimeoutError,
)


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


def test_oversized_row_returns_an_error_without_closing_the_session(tmp_path: Path) -> None:
    path = tmp_path / "large-row.parquet"
    writer = duckdb.connect(":memory:")
    try:
        writer.sql(f"SELECT 1 AS id, repeat('x', {MAX_RESPONSE_BYTES}) AS note").write_parquet(str(path))
    finally:
        writer.close()

    async def exercise() -> None:
        async with RowWorkerSession(path, tie_break_column="id", timeout_seconds=30) as session:
            with pytest.raises(WorkerOutputTooLargeError):
                await session.fetch_rows(RowRequest(start_row=0, end_row=1))
            assert session.is_running
            empty = await session.fetch_rows(RowRequest(start_row=1, end_row=2))
            assert empty.rows == ()

    asyncio.run(exercise())


def test_worker_environment_excludes_slack_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SLACK_BOT_TOKEN", "test-token")
    assert "SLACK_BOT_TOKEN" not in runner._worker_environment()


@pytest.mark.parametrize("timeout_seconds", [0.0, -1.0, float("nan"), float("inf"), MAX_TIMEOUT_SECONDS + 1])
def test_worker_rejects_timeouts_outside_the_allowed_range(timeout_seconds: float) -> None:
    with pytest.raises(ValueError, match="at most 600 seconds"):
        RowWorkerSession(Path("unused.parquet"), tie_break_column="id", timeout_seconds=timeout_seconds)
