"""Check the hosted worker client stays independent of execution implementations."""

import subprocess
import sys


def test_supervisor_client_does_not_load_execution_modules() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from slack_parquet_viewer.worker.supervisor.client import SupervisorHttpClient; "
            "forbidden = {'duckdb', 'aiodocker', 'slack_parquet_viewer.worker.supervisor.manager', "
            "'slack_parquet_viewer.worker.container.runner', 'slack_parquet_viewer.data.sql_snapshot'}; "
            "assert not forbidden.intersection(sys.modules), forbidden.intersection(sys.modules)",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
