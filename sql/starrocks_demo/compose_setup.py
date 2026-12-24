"""Compose setup sidecar for initializing and verifying the local StarRocks demo.

Runs inside the root Compose stack without installing Rowside and exposes the
verified reader secret to host workers only after setup and privilege probes
succeed.
"""

import os
import subprocess
from pathlib import Path

from .bootstrap import prepare_database
from .reader_password import validate_reader_password

READER_SECRET = Path("/local/starrocks-demo-reader.secret")


def main() -> None:
    """Bootstrap StarRocks and write `READER_SECRET` (`0o600`) only after all checks pass.

    Reads and validates `ROWSIDE_STARROCKS_READER_PASSWORD` before contacting
    StarRocks, runs `prepare_database`, and probes positive and negative
    `rowside_reader` grants over `127.0.0.1:9030`. Leaves `READER_SECRET`
    untouched if `KeyError`, `ValueError`, or `RuntimeError` is raised.
    """
    password = os.environ["ROWSIDE_STARROCKS_READER_PASSWORD"]
    validate_reader_password(password)

    prepare_database(_query, password)
    _verify_reader(password)
    READER_SECRET.write_text(password + "\n", encoding="utf-8")
    READER_SECRET.chmod(0o600)
    print("StarRocks demo ready: 240 synthetic orders.", flush=True)


def _verify_reader(password: str) -> None:
    count = _reader_query(password, "SELECT count(*) FROM rowside_demo.orders;")
    if count.returncode or count.stdout.strip() != b"240":
        raise RuntimeError("The StarRocks reader cannot see 240 orders")
    # IF NOT EXISTS checks CREATE without replacing the existing orders table.
    for statement in (
        "CREATE TABLE IF NOT EXISTS rowside_demo.orders LIKE rowside_demo.orders;",
        "INSERT INTO rowside_demo.orders SELECT * FROM rowside_demo.orders WHERE false;",
        "SELECT * FROM rowside_demo.private_orders;",
    ):
        denied = _reader_query(password, statement)
        if denied.returncode == 0 or b"access denied" not in denied.stderr.lower():
            raise RuntimeError("The StarRocks reader has broader access than intended")


def _query(statement: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["mysql", "-h", "127.0.0.1", "-P", "9030", "-u", "root", "-N", "-B", "-s"],
        input=statement.encode("utf-8"),
        capture_output=True,
        check=False,
    )


def _reader_query(password: str, statement: str) -> subprocess.CompletedProcess[bytes]:
    environment = {**os.environ, "MYSQL_PWD": password}
    return subprocess.run(
        ["mysql", "-h", "127.0.0.1", "-P", "9030", "-u", "rowside_reader", "-D", "rowside_demo", "-N", "-B", "-s"],
        input=statement.encode("utf-8"),
        env=environment,
        capture_output=True,
        check=False,
    )


if __name__ == "__main__":
    main()
