"""Check the hosted worker client stays independent of execution implementations."""

import subprocess
import sys


def test_supervisor_client_does_not_load_execution_modules() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from rowside.worker.supervisor.client import SupervisorHttpClient; "
            "from rowside.hosted.pg_client import DatabaseSupervisorClient; "
            "from rowside.hosted.query_manager import HostedQueryManager; "
            "forbidden = {'duckdb', 'aiodocker', 'rowside.worker.supervisor.manager', "
            "'rowside.worker.container.runner', 'rowside.data.sql_snapshot'}; "
            "assert not forbidden.intersection(sys.modules), forbidden.intersection(sys.modules)",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
