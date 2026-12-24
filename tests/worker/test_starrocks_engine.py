"""Check StarRocks worker admission and restricted catalog queries."""

import json
from io import StringIO
from pathlib import Path
from time import monotonic, sleep

import pytest
from pydantic import SecretStr

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerResponse, DatabaseWorkerStart
from rowside.worker.starrocks_engine import StarRocksWorkerEngine, serve_starrocks_worker


class _Cursor:
    def __init__(self, statements: list[tuple[str, object]]) -> None:
        self.statements = statements

    def __enter__(self) -> "_Cursor":
        return self

    def __exit__(self, *_args: object) -> None:
        pass

    def execute(self, sql: str, params: object) -> None:
        self.statements.append((sql, params))

    def fetchall(self) -> tuple[tuple[str, str, str, str], ...]:
        return (("orders", "order_id", "BIGINT", "BASE TABLE"), ("orders", "amount", "DECIMAL", "BASE TABLE"))


class _Connection:
    def __init__(self) -> None:
        self.statements: list[tuple[str, object]] = []
        self.closed = False

    def cursor(self) -> _Cursor:
        return _Cursor(self.statements)

    def close(self) -> None:
        self.closed = True


def test_starrocks_metadata_uses_configured_database_and_closes_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    start = _start()
    connection = _Connection()
    options: dict[str, object] = {}

    def connect(**kwargs: object) -> _Connection:
        options.update(kwargs)
        return connection

    engine = StarRocksWorkerEngine(start, DatabaseSnapshotStore(export_directory=Path(".")))
    replies: list[DatabaseWorkerResponse] = []
    monkeypatch.setattr("rowside.worker.starrocks_engine.connect_starrocks", connect)
    monkeypatch.setattr(engine, "_write", replies.append)
    request = DatabaseWorkerRequest(request_id="a" * 32, owner="owner", viewer_key="T123:U123", operation="metadata")
    try:
        engine.submit(request)
        deadline = monotonic() + 2
        while not replies and monotonic() < deadline:
            sleep(0.01)
        assert len(replies) == 1
        assert replies[0].error is None
        assert replies[0].result["database_name"] == "rowside_demo"
        assert [column["table_name"] for column in replies[0].result["columns"]] == ["orders", "orders"]
        assert options["transport"] == "starrocks_demo"
        assert connection.closed
        assert connection.statements[0][1] == ("rowside_demo",)
        assert "information_schema.columns" in connection.statements[0][0]
        assert "t.TABLE_CATALOG = 'def'" in connection.statements[0][0]
    finally:
        engine.close()


def test_starrocks_engine_and_probe_forward_tls_and_forwarder_options(monkeypatch: pytest.MonkeyPatch) -> None:
    start = DatabaseWorkerStart(
        resource_id="warehouse",
        kind="starrocks",
        host="starrocks.corp.example.com",
        port=9030,
        connect_host="egress-warehouse",
        connect_port=19030,
        ca_cert_path="/certs/ca.pem",
        database="rowside_demo",
        username="reader",
        password=SecretStr("secret"),
        transport="verify_full",
    )
    calls: list[dict[str, object]] = []

    def fake_connect(**kwargs: object) -> _Connection:
        calls.append(dict(kwargs))
        return _Connection()

    monkeypatch.setattr("rowside.worker.starrocks_engine.connect_starrocks", fake_connect)
    handshake = start.model_dump(mode="json")
    handshake["password"] = "secret"
    monkeypatch.setattr("sys.stdin", StringIO(json.dumps(handshake) + "\n"))
    output = StringIO()
    monkeypatch.setattr("sys.stdout", output)

    serve_starrocks_worker()

    assert output.getvalue() == "READY\n"
    assert len(calls) == 1
    assert calls[0]["host"] == "starrocks.corp.example.com"
    assert calls[0]["port"] == 9030
    assert calls[0]["connect_host"] == "egress-warehouse"
    assert calls[0]["connect_port"] == 19030
    assert calls[0]["ca_cert_path"] == "/certs/ca.pem"
    assert calls[0]["transport"] == "verify_full"

    engine = StarRocksWorkerEngine(start, DatabaseSnapshotStore(export_directory=Path(".")))
    replies: list[DatabaseWorkerResponse] = []
    monkeypatch.setattr(engine, "_write", replies.append)
    try:
        engine.submit(
            DatabaseWorkerRequest(request_id="b" * 32, owner="owner", viewer_key="T123:U123", operation="metadata")
        )
        deadline = monotonic() + 2
        while not replies and monotonic() < deadline:
            sleep(0.01)
    finally:
        engine.close()

    assert len(replies) == 1
    assert replies[0].error is None
    assert len(calls) == 2
    assert calls[1] == calls[0]


def _start() -> DatabaseWorkerStart:
    return DatabaseWorkerStart(
        resource_id="warehouse",
        kind="starrocks",
        host="starrocks",
        port=9030,
        database="rowside_demo",
        username="reader",
        password=SecretStr("secret"),
        transport="starrocks_demo",
    )
