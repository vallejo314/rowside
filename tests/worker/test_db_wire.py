"""Preserve database worker response framing and byte limits."""

from io import StringIO
from threading import Lock

import pytest

from rowside.worker.db_protocol import DatabaseWorkerResponse
from rowside.worker.pg_engine import PgWorkerEngine
from rowside.worker.starrocks_engine import StarRocksWorkerEngine

type EngineType = type[PgWorkerEngine] | type[StarRocksWorkerEngine]


class _Output(StringIO):
    def __init__(self, lock: Lock) -> None:
        super().__init__()
        self.lock = lock
        self.events: list[str] = []

    def write(self, value: str) -> int:
        assert self.lock.locked()
        self.events.append("write")
        return super().write(value)

    def flush(self) -> None:
        assert self.lock.locked()
        self.events.append("flush")
        super().flush()


@pytest.mark.parametrize("engine_type", [PgWorkerEngine, StarRocksWorkerEngine])
@pytest.mark.parametrize("overflow", [False, True])
def test_response_budget_and_locked_frame(
    engine_type: EngineType, overflow: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = DatabaseWorkerResponse(request_id="a" * 32, result={"text": "雪" * 10})
    payload = response.model_dump_json()
    assert len(payload.encode("utf-8")) > len(payload)
    limit = len(payload.encode("utf-8")) - int(overflow)
    lock = Lock()
    output = _Output(lock)
    engine = engine_type.__new__(engine_type)
    monkeypatch.setattr(engine, "_max_response_bytes", limit, raising=False)
    monkeypatch.setattr(engine, "_output_lock", lock, raising=False)
    monkeypatch.setattr("sys.stdout", output)

    engine._write(response)

    expected = (
        DatabaseWorkerResponse(request_id=response.request_id, error="result_too_large") if overflow else response
    )
    assert output.getvalue() == expected.model_dump_json() + "\n"
    assert output.events == ["write", "flush"]
    assert not lock.locked()
