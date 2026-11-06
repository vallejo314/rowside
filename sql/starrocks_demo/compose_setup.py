"""Prepare StarRocks and check reader access from the Compose sidecar."""

import os
import re
import subprocess
from pathlib import Path

from .bootstrap import prepare_database

READER_SECRET = Path("/local/starrocks-demo-reader.secret")


def main() -> None:
    """Store the reader password after setup and access checks succeed."""
    password = os.environ["ROWSIDE_STARROCKS_READER_PASSWORD"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,}", password):
        raise ValueError("The StarRocks reader password must have at least 16 letters, digits, underscores, or hyphens")

    prepare_database(_query, password)
    _verify_reader(password)
    READER_SECRET.write_text(password + "\n", encoding="utf-8")
    READER_SECRET.chmod(0o600)
    print("StarRocks demo ready: 240 synthetic orders.", flush=True)


def _verify_reader(password: str) -> None:
    count = _reader_query(password, "SELECT count(*) FROM rowside_demo.orders;")
    if count.returncode or count.stdout.strip() != b"240":
        raise RuntimeError("The StarRocks reader cannot see 240 orders")
    for statement in (
        "CREATE TABLE rowside_demo.denied (value INT);",
        "INSERT INTO rowside_demo.orders SELECT * FROM rowside_demo.orders WHERE false;",
        "SELECT * FROM rowside_demo.private_orders;",
    ):
        denied = _reader_query(password, statement)
        if denied.returncode == 0 or b"denied" not in denied.stderr.lower():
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
