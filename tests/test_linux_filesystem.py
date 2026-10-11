"""Exercise Landlock file rules in isolated Linux x86_64 worker processes."""

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from slack_parquet_viewer.demo.fixture import write_example_parquet
from slack_parquet_viewer.domain.row_request import RowRequest
from slack_parquet_viewer.worker.runner import RowWorkerSession

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Landlock checks require Linux")


def test_landlock_allows_source_and_scratch_but_denies_sibling(tmp_path: Path) -> None:
    source = tmp_path / "approved.parquet"
    denied = tmp_path / "private.txt"
    scratch = tmp_path / "scratch"
    source.write_text("approved", encoding="utf-8")
    denied.write_text("private", encoding="utf-8")
    scratch.mkdir()
    script = f"""
from pathlib import Path
from slack_parquet_viewer.worker.linux_filesystem import restrict_linux_filesystem

source = Path({str(source)!r})
denied = Path({str(denied)!r})
scratch = Path({str(scratch)!r})
restrict_linux_filesystem(source, scratch)
assert source.read_text(encoding="utf-8") == "approved"
try:
    source.write_text("changed", encoding="utf-8")
except PermissionError:
    pass
else:
    raise AssertionError("Approved source must remain read-only")
(scratch / "spill.tmp").write_text("temporary", encoding="utf-8")
assert (scratch / "spill.tmp").read_text(encoding="utf-8") == "temporary"
try:
    denied.read_text(encoding="utf-8")
except PermissionError:
    print("isolated")
else:
    print("leaked")
"""
    completed = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "isolated"


def test_worker_reads_approved_parquet_under_landlock(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        async with RowWorkerSession(path, tie_break_column="id") as session:
            rows = await session.fetch_rows(RowRequest(start_row=0, end_row=1))
            schema = await session.fetch_schema()
            values = await session.fetch_values("status")
            assert rows.rows[0][0] == 1
            assert schema.columns[0].name == "id"
            assert values.kind == "values"

    asyncio.run(exercise())
