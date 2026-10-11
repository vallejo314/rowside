"""Exercise Linux resource limits on worker subprocesses."""

import asyncio
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from typing import Any, cast

import pytest

from slack_parquet_viewer.demo.fixture import write_example_parquet
from slack_parquet_viewer.worker.linux_limits import MAX_ADDRESS_SPACE_BYTES, MAX_CPU_SECONDS
from slack_parquet_viewer.worker.runner import RowWorkerSession

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux resource limits require Linux")

_TEST_ADDRESS_SPACE_BYTES = 128 * 1024 * 1024  # 128 MiB for the test child.
_OVER_LIMIT_BYTES = 256 * 1024 * 1024  # 256 MiB allocation that must fail.


def test_linux_address_space_limit_rejects_large_allocation() -> None:
    script = f"""
import resource
from slack_parquet_viewer.worker.linux_limits import apply_linux_worker_limits

apply_linux_worker_limits(address_space_bytes={_TEST_ADDRESS_SPACE_BYTES}, cpu_seconds=30)
address_soft, address_hard = resource.getrlimit(resource.RLIMIT_AS)
cpu_soft, cpu_hard = resource.getrlimit(resource.RLIMIT_CPU)
assert 0 < address_soft <= {_TEST_ADDRESS_SPACE_BYTES} and address_hard == address_soft
assert 0 < cpu_soft <= 30 and cpu_hard == cpu_soft
try:
    bytearray({_OVER_LIMIT_BYTES})
except MemoryError:
    print("limited")
else:
    print("unlimited")
"""
    completed = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "limited"


def test_row_worker_starts_with_linux_limits(tmp_path: Path) -> None:
    # Windows type stubs omit the Linux-only resource API.
    resource = cast(Any, import_module("resource"))
    path = write_example_parquet(tmp_path / "orders.parquet")

    async def exercise() -> None:
        async with RowWorkerSession(path, tie_break_column="id") as session:
            process_id = session.process_id
            assert process_id is not None
            address_soft, address_hard = resource.prlimit(process_id, resource.RLIMIT_AS)
            cpu_soft, cpu_hard = resource.prlimit(process_id, resource.RLIMIT_CPU)
            assert 0 < address_soft <= MAX_ADDRESS_SPACE_BYTES
            assert address_hard == address_soft
            assert 0 < cpu_soft <= MAX_CPU_SECONDS
            assert cpu_hard == cpu_soft

    asyncio.run(exercise())
