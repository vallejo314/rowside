"""Check scheduling parity for PostgreSQL and StarRocks workers."""

from collections.abc import Callable
from pathlib import Path
from threading import Event, Lock
from time import monotonic, sleep

import pytest
from pydantic import SecretStr

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.domain.db_resource import DatabaseKind
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerResponse, DatabaseWorkerStart
from rowside.worker.pg_engine import PgWorkerEngine
from rowside.worker.starrocks_engine import StarRocksWorkerEngine


@pytest.mark.parametrize("kind", ["postgres", "starrocks"])
def test_one_active_job_per_viewer_and_queued_cancellation(kind: DatabaseKind, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine(kind, pool_max=2)
    started_a = Event()
    started_b = Event()
    release = Event()
    active: dict[str, int] = {}
    peak: dict[str, int] = {}
    lock = Lock()
    replies: list[DatabaseWorkerResponse] = []

    def execute(request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        with lock:
            active[request.viewer_key] = active.get(request.viewer_key, 0) + 1
            peak[request.viewer_key] = max(peak.get(request.viewer_key, 0), active[request.viewer_key])
        if request.request_id == _id(1):
            started_a.set()
            assert release.wait(3)
        elif request.request_id == _id(5):
            started_b.set()
            assert release.wait(3)
        with lock:
            active[request.viewer_key] -= 1
        return DatabaseWorkerResponse(request_id=request.request_id, result={"ok": True})

    monkeypatch.setattr(engine, "_execute", execute)
    monkeypatch.setattr(engine, "_write", replies.append)
    try:
        engine.submit(_request(1, "A"))
        assert started_a.wait(2)
        engine.submit(_request(2, "A"))
        engine.submit(_request(3, "A"))
        engine.submit(_request(4, "A"))
        engine.submit(_request(3, "A"))
        engine.submit(_request(5, "B"))
        assert started_b.wait(2)
        assert not any(reply.request_id in {_id(2), _id(3)} and reply.error is None for reply in replies)
        engine.cancel(_id(2))
        assert _wait_until(lambda: len(replies) >= 3)
        assert [reply.error for reply in replies if reply.request_id in {_id(4), _id(2)}] == ["capacity", "cancelled"]
        release.set()
        assert _wait_until(lambda: len(replies) == 6)
        assert peak == {"A": 1, "B": 1}
        assert all(reply.request_id != _id(2) or reply.error == "cancelled" for reply in replies)
    finally:
        release.set()
        engine.close()


@pytest.mark.parametrize("kind", ["postgres", "starrocks"])
def test_active_cancellation_discards_a_late_result(kind: DatabaseKind, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine(kind, pool_max=1)
    started = Event()
    release = Event()
    replies: list[DatabaseWorkerResponse] = []
    removed: list[tuple[str, str, str]] = []

    def execute(request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        started.set()
        assert release.wait(3)
        return DatabaseWorkerResponse(request_id=request.request_id, result={"result_id": "late-result"})

    monkeypatch.setattr(engine, "_execute", execute)
    monkeypatch.setattr(engine, "_write", replies.append)
    monkeypatch.setattr(
        engine._store, "remove", lambda owner, resource, result: removed.append((owner, resource, result))
    )
    try:
        engine.submit(_request(1, "A").model_copy(update={"operation": "run"}))
        assert started.wait(2)
        engine.cancel(_id(1))
        release.set()
        assert _wait_until(lambda: len(replies) == 1)
        assert replies[0].error == "cancelled"
        assert removed == [("owner", "integration", "late-result")]
    finally:
        release.set()
        engine.close()


@pytest.mark.parametrize("kind", ["postgres", "starrocks"])
def test_global_pending_cap(kind: DatabaseKind, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine(kind, pool_max=1)
    started = Event()
    release = Event()
    replies: list[DatabaseWorkerResponse] = []

    def execute(request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        started.set()
        assert release.wait(3)
        return DatabaseWorkerResponse(request_id=request.request_id, result={"ok": True})

    monkeypatch.setattr(engine, "_execute", execute)
    monkeypatch.setattr(engine, "_write", replies.append)
    try:
        engine.submit(_request(1, "A"))
        assert started.wait(2)
        for number in range(2, 42):
            engine.submit(_request(number, f"viewer-{number}"))
        engine.submit(_request(42, "last-viewer"))
        assert [(reply.request_id, reply.error) for reply in replies] == [(_id(42), "capacity")]
    finally:
        release.set()
        engine.close()


@pytest.mark.parametrize("kind", ["postgres", "starrocks"])
def test_dispatch_serves_waiting_viewers_before_returning_to_first(
    kind: DatabaseKind, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _engine(kind, pool_max=1)
    started = Event()
    release = Event()
    order: list[str] = []
    replies: list[DatabaseWorkerResponse] = []

    def execute(request: DatabaseWorkerRequest) -> DatabaseWorkerResponse:
        order.append(request.viewer_key)
        if request.request_id == _id(1):
            started.set()
            assert release.wait(3)
        return DatabaseWorkerResponse(request_id=request.request_id, result={"ok": True})

    monkeypatch.setattr(engine, "_execute", execute)
    monkeypatch.setattr(engine, "_write", replies.append)
    try:
        engine.submit(_request(1, "A"))
        assert started.wait(2)
        engine.submit(_request(2, "B"))
        engine.submit(_request(3, "C"))
        engine.submit(_request(4, "A"))
        release.set()
        assert _wait_until(lambda: len(replies) == 4)
        assert order == ["A", "B", "C", "A"]
    finally:
        release.set()
        engine.close()


def _engine(kind: DatabaseKind, *, pool_max: int) -> PgWorkerEngine | StarRocksWorkerEngine:
    start = DatabaseWorkerStart(
        resource_id="integration",
        kind=kind,
        host="127.0.0.1",
        port=1,
        database="unused",
        username="unused",
        password=SecretStr("unused"),
        transport="verify_full",
        pool_max=pool_max,
    )
    if kind == "postgres":
        return PgWorkerEngine(start, DatabaseSnapshotStore(export_directory=Path(".")))
    return StarRocksWorkerEngine(start, DatabaseSnapshotStore(export_directory=Path(".")))


def _request(number: int, viewer: str) -> DatabaseWorkerRequest:
    return DatabaseWorkerRequest(request_id=_id(number), owner="owner", viewer_key=viewer, operation="metadata")


def _id(number: int) -> str:
    return f"{number:032x}"


def _wait_until(predicate: Callable[[], bool]) -> bool:
    deadline = monotonic() + 3
    while monotonic() < deadline:
        if predicate():
            return True
        sleep(0.01)
    return False
