"""Check database worker startup and line-by-line command handling."""

from dataclasses import dataclass, field
from io import StringIO
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from rowside.domain.db_query import DatabaseSourceUnavailableError
from rowside.worker import pg_engine, starrocks_engine
from rowside.worker.db_protocol import DatabaseWorkerCancel, DatabaseWorkerRequest, DatabaseWorkerStart


@dataclass
class _Handler:
    events: list[object] = field(default_factory=list)

    def submit(self, request: DatabaseWorkerRequest) -> None:
        self.events.append(("submit", request.request_id))

    def cancel(self, request_id: str) -> None:
        self.events.append(("cancel", request_id))

    def close(self) -> None:
        self.events.append("close")


@pytest.mark.parametrize("kind", ["postgres", "starrocks"])
@pytest.mark.parametrize(
    "invalid", ["null", "1", "true", "[]", '"text"', "not json", '{"cancel_request_id":"bad"}', '{"extra":1}']
)
def test_worker_skips_invalid_lines_and_continues(kind: str, invalid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = _Handler()
    probe_events: list[str] = []
    monkeypatch.setattr(pg_engine, "PgWorkerEngine", lambda *_args: handler)
    monkeypatch.setattr(starrocks_engine, "StarRocksWorkerEngine", lambda *_args: handler)
    monkeypatch.setattr(
        starrocks_engine,
        "connect_starrocks",
        lambda **_kwargs: SimpleNamespace(close=lambda: probe_events.append("close")),
    )
    request = DatabaseWorkerRequest(request_id="a" * 32, owner="owner", viewer_key="viewer", operation="metadata")
    cancel = DatabaseWorkerCancel(cancel_request_id=request.request_id)
    source = StringIO(
        "\n".join([_start(kind).model_dump_json(), invalid, request.model_dump_json(), cancel.model_dump_json()]) + "\n"
    )
    output = StringIO()
    monkeypatch.setattr("sys.stdin", source)
    monkeypatch.setattr("sys.stdout", output)

    _serve(kind)

    assert handler.events == [("submit", request.request_id), ("cancel", request.request_id), "close"]
    assert output.getvalue() == "READY\n"
    assert probe_events == (["close"] if kind == "starrocks" else [])


@pytest.mark.parametrize("kind", ["postgres", "starrocks"])
@pytest.mark.parametrize("scenario", ["empty", "invalid", "wrong_kind", "wrong_transport"])
def test_rejected_startup_never_announces_ready(kind: str, scenario: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Rejected startup created an engine or opened a connection")

    start = _start(kind)
    if scenario == "wrong_kind":
        start = start.model_copy(update={"kind": "postgres" if kind == "starrocks" else "starrocks"})
    if scenario == "wrong_transport":
        start = start.model_copy(update={"transport": "isolated_local" if kind == "starrocks" else "starrocks_demo"})
    line = "" if scenario == "empty" else "{}\n" if scenario == "invalid" else start.model_dump_json() + "\n"
    output = StringIO()
    monkeypatch.setattr(pg_engine, "PgWorkerEngine", unexpected)
    monkeypatch.setattr(starrocks_engine, "StarRocksWorkerEngine", unexpected)
    monkeypatch.setattr(starrocks_engine, "connect_starrocks", unexpected)
    monkeypatch.setattr("sys.stdin", StringIO(line))
    monkeypatch.setattr("sys.stdout", output)

    _serve(kind)

    assert output.getvalue() == ""


def test_starrocks_probe_failure_never_announces_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_probe(**_kwargs: object) -> None:
        raise DatabaseSourceUnavailableError("Unavailable")

    def unexpected(*_args: object) -> None:
        pytest.fail("Failed probe created an engine")

    output = StringIO()
    monkeypatch.setattr(starrocks_engine, "connect_starrocks", fail_probe)
    monkeypatch.setattr(starrocks_engine, "StarRocksWorkerEngine", unexpected)
    monkeypatch.setattr("sys.stdin", StringIO(_start("starrocks").model_dump_json() + "\n"))
    monkeypatch.setattr("sys.stdout", output)

    _serve("starrocks")

    assert output.getvalue() == ""


@pytest.mark.parametrize("kind", ["postgres", "starrocks"])
def test_ready_precedes_dispatch_and_handler_failure_closes_engine(kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = _Handler()
    output = StringIO()
    request = DatabaseWorkerRequest(request_id="a" * 32, owner="owner", viewer_key="viewer", operation="metadata")

    def submit(message: DatabaseWorkerRequest) -> None:
        assert output.getvalue() == "READY\n"
        handler.events.append(("submit", message.request_id))
        raise RuntimeError("test failure")

    monkeypatch.setattr(handler, "submit", submit)
    monkeypatch.setattr(pg_engine, "PgWorkerEngine", lambda *_args: handler)
    monkeypatch.setattr(starrocks_engine, "StarRocksWorkerEngine", lambda *_args: handler)
    monkeypatch.setattr(starrocks_engine, "connect_starrocks", lambda **_kwargs: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr("sys.stdin", StringIO(_start(kind).model_dump_json() + "\n" + request.model_dump_json() + "\n"))
    monkeypatch.setattr("sys.stdout", output)

    with pytest.raises(RuntimeError, match="test failure"):
        _serve(kind)

    assert handler.events == [("submit", request.request_id), "close"]


def _start(kind: str) -> DatabaseWorkerStart:
    return DatabaseWorkerStart(
        resource_id="warehouse",
        kind="starrocks" if kind == "starrocks" else "postgres",
        host="unused",
        port=1,
        database="unused",
        username="unused",
        password=SecretStr("unused"),
        transport="starrocks_demo" if kind == "starrocks" else "verify_full",
    )


def _serve(kind: str) -> None:
    if kind == "postgres":
        pg_engine.serve_pg_worker()
    else:
        starrocks_engine.serve_starrocks_worker()
