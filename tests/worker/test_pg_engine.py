"""Check admission across logical viewers before the database pool."""

from collections import Counter
from pathlib import Path
from threading import Lock
from time import monotonic, sleep

import pytest
from pydantic import SecretStr

from rowside.data.db_snapshot import DatabaseSnapshotStore
from rowside.domain.db_query import DatabaseCatalog
from rowside.worker.db_protocol import DatabaseWorkerRequest, DatabaseWorkerResponse, DatabaseWorkerStart
from rowside.worker.pg_engine import PgWorkerEngine


def test_twenty_viewers_share_three_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    start = DatabaseWorkerStart(
        resource_id="integration",
        host="127.0.0.1",
        port=1,
        database="unused",
        username="unused",
        password=SecretStr("unused"),
        transport="verify_full",
        pool_max=3,
    )
    engine = PgWorkerEngine(start, DatabaseSnapshotStore(export_directory=Path(".")))
    lock = Lock()
    active = 0
    peak = 0
    replies: list[DatabaseWorkerResponse] = []

    def operation(_request: DatabaseWorkerRequest) -> DatabaseCatalog:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        sleep(0.01)
        with lock:
            active -= 1
        return DatabaseCatalog(database_name="demo", columns=())

    monkeypatch.setattr(engine, "_operation", operation)
    monkeypatch.setattr(engine, "_write", replies.append)
    for n in range(20):
        engine.submit(
            DatabaseWorkerRequest(
                request_id=f"{n:032x}", owner=f"session-{n}", viewer_key=f"viewer-{n}", operation="metadata"
            )
        )
    deadline = monotonic() + 3
    while len(replies) < 20 and monotonic() < deadline:
        sleep(0.01)
    engine.close()
    assert peak == 3
    assert Counter(reply.request_id for reply in replies) == Counter(f"{n:032x}" for n in range(20))
    assert all(reply.error is None for reply in replies)
