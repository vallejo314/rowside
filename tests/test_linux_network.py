"""Exercise the Linux worker's private IP network namespace."""

import asyncio
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from slack_parquet_viewer.demo.fixture import write_example_parquet
from slack_parquet_viewer.domain.row_request import RowRequest
from slack_parquet_viewer.worker.runner import RowWorkerSession

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Network namespaces require Linux")


def test_linux_network_namespace_cannot_reach_parent_loopback() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        script = f"""
import os
import socket
from slack_parquet_viewer.worker.linux_network import isolate_linux_network

original = os.readlink("/proc/self/ns/net")
isolate_linux_network()
assert os.readlink("/proc/self/ns/net") != original
try:
    connection = socket.create_connection(("127.0.0.1", {port}), timeout=1)
except OSError:
    print("isolated")
else:
    connection.close()
    print("connected")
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


def test_row_worker_isolated_from_parent_network(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    parent_network = os.readlink("/proc/self/ns/net")

    async def exercise() -> None:
        async with RowWorkerSession(path, tie_break_column="id") as session:
            process_id = session.process_id
            assert process_id is not None
            assert os.readlink(f"/proc/{process_id}/ns/net") != parent_network
            block = await session.fetch_rows(RowRequest(start_row=0, end_row=1))
            assert block.rows[0][0] == 1

    asyncio.run(exercise())
