"""Check the StarRocks fingerprint and explicit transport settings."""

from typing import Any

import pytest

from rowside.data.starrocks_connection import connect_starrocks, is_starrocks_fingerprint
from rowside.domain.db_query import DatabaseSourceUnavailableError


class _Cursor:
    def __init__(self, fingerprint: object, current: object | None = None) -> None:
        self.fingerprint = fingerprint
        self.current = current
        self.statements: list[str] = []

    def __enter__(self) -> "_Cursor":
        return self

    def __exit__(self, *_args: object) -> None:
        pass

    def execute(self, sql: str) -> None:
        self.statements.append(sql)

    def fetchone(self) -> tuple[object, ...]:
        if self.statements[-1] == "SELECT catalog(), database()":
            return ("default_catalog", "rowside_demo")
        return (self.current if self.statements[-1] == "SELECT current_version()" else self.fingerprint,)


class _Connection:
    def __init__(self, fingerprint: object, current: object | None = None) -> None:
        self.cursor_value = _Cursor(fingerprint, current)
        self.closed = False

    def cursor(self) -> _Cursor:
        return self.cursor_value

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize("transport", ["verify_full", "starrocks_demo"])
def test_connection_checks_identity_and_sets_limits(monkeypatch: pytest.MonkeyPatch, transport: str) -> None:
    connection = _Connection("4.0.14-7c18dd9", "4.0.14-7c18dd9")
    arguments: dict[str, Any] = {}

    def fake_connect(**kwargs: Any) -> _Connection:
        arguments.update(kwargs)
        return connection

    monkeypatch.setattr("rowside.data.starrocks_connection.pymysql.connect", fake_connect)
    connect_starrocks(**_options(transport))
    assert not connection.closed
    assert arguments["ssl_disabled"] is (transport == "starrocks_demo")
    assert arguments["ssl_verify_cert"] is (transport == "verify_full")
    assert arguments["ssl_verify_identity"] is (transport == "verify_full")
    assert arguments["charset"] == "utf8mb4"
    assert connection.cursor_value.statements == [
        "SELECT @@version_comment",
        "SELECT current_version()",
        "SET CATALOG default_catalog",
        "USE `rowside_demo`",
        "SELECT catalog(), database()",
        "SET sql_dialect = 'starrocks'",
        "SET query_timeout = 15",
        "SET query_mem_limit = 134217728",
    ]


@pytest.mark.parametrize("fingerprint", ["MySQL Community Server", "MariaDB Server", "8.0.33", None])
def test_connection_rejects_other_servers_without_disclosing_fingerprint(
    monkeypatch: pytest.MonkeyPatch, fingerprint: object
) -> None:
    connection = _Connection(fingerprint)
    monkeypatch.setattr("rowside.data.starrocks_connection.pymysql.connect", lambda **_kwargs: connection)

    with pytest.raises(DatabaseSourceUnavailableError, match="not StarRocks") as raised:
        connect_starrocks(**_options("verify_full"))
    assert connection.closed
    assert str(fingerprint) not in str(raised.value)
    assert connection.cursor_value.statements == ["SELECT @@version_comment"]


@pytest.mark.parametrize(
    ("comment", "current", "expected"),
    [
        ("StarRocks version 2.1.2", "2.1.2 0782ad7", True),
        ("StarRocks version 2.1.2", "2.1.23 0782ad7", False),
        ("4.0.14-7c18dd9", "4.0.14-other", False),
    ],
    ids=["matching-legacy-version", "different-release", "different-build"],
)
def test_starrocks_fingerprint_requires_matching_current_version(comment: str, current: str, expected: bool) -> None:
    assert is_starrocks_fingerprint(comment, current) is expected


def _options(transport: str) -> dict[str, Any]:
    return {
        "host": "starrocks" if transport == "starrocks_demo" else "warehouse.example.com",
        "port": 9030,
        "database": "rowside_demo",
        "username": "reader",
        "password": "secret",
        "transport": transport,
    }
