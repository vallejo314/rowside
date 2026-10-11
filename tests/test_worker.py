"""Exercise the child-process row boundary over generated Parquet data."""

import subprocess
from pathlib import Path
from typing import Any

import pytest

from slack_parquet_viewer.demo.fixture import write_example_parquet
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.string_filter import ValuesFilter
from slack_parquet_viewer.worker import runner
from slack_parquet_viewer.worker.runner import MAX_TIMEOUT_SECONDS, WorkerTimeoutError, fetch_rows_in_worker


def test_worker_returns_a_filtered_row_block(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    request = RowRequest(
        start_row=0,
        end_row=2,
        sorts=(SortKey(column="amount", direction="desc"),),
        filters={"status": ValuesFilter(kind="values", values=("active",))},
    )

    block = fetch_rows_in_worker(request, path, tie_break_column="id", timeout_seconds=MAX_TIMEOUT_SECONDS)

    assert [row[0] for row in block.rows] == [400, 397]
    assert block.end_of_result is False


def test_worker_timeout_reaps_its_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    spawned: list[subprocess.Popen[str]] = []
    original_popen = subprocess.Popen

    def track_popen(*args: Any, **kwargs: Any) -> subprocess.Popen[str]:
        process: subprocess.Popen[str] = original_popen(*args, **kwargs)
        spawned.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", track_popen)
    with pytest.raises(WorkerTimeoutError):
        fetch_rows_in_worker(RowRequest(start_row=0, end_row=1), path, tie_break_column="id", timeout_seconds=1e-6)

    assert len(spawned) == 1
    assert spawned[0].poll() is not None


def test_worker_environment_excludes_slack_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SLACK_BOT_TOKEN", "test-token")
    assert "SLACK_BOT_TOKEN" not in runner._worker_environment()


@pytest.mark.parametrize("timeout_seconds", [0.0, -1.0, float("nan"), float("inf"), MAX_TIMEOUT_SECONDS + 1])
def test_worker_rejects_timeouts_outside_the_allowed_range(timeout_seconds: float) -> None:
    with pytest.raises(ValueError, match="at most 600 seconds"):
        fetch_rows_in_worker(
            RowRequest(start_row=0, end_row=1),
            Path("unused.parquet"),
            tie_break_column="id",
            timeout_seconds=timeout_seconds,
        )
