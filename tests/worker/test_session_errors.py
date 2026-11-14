"""Check file-worker failure translation and session stop behavior."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from rowside.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from rowside.domain.workbook import WorkbookError, WorkbookFailure
from rowside.worker.container.runner import ContainerWorkerSession
from rowside.worker.errors import InvalidSourceError, WorkerOutputTooLargeError, WorkerProcessError
from rowside.worker.protocol import WorkerErrorResponse


@pytest.mark.parametrize(
    ("failure", "expected", "message"),
    [
        (WorkerErrorResponse(code="invalid_sql", detail="Query rejected"), InvalidSqlError, "Query rejected"),
        (
            WorkerErrorResponse(
                code="invalid_workbook",
                workbook_failure=WorkbookFailure(reason="invalid_selection", detail="Choose data"),
            ),
            WorkbookError,
            "Choose data",
        ),
        (WorkerErrorResponse(code="invalid_source"), InvalidSourceError, "Assigned file cannot be previewed"),
        (
            WorkerErrorResponse(code="result_too_large"),
            SqlSnapshotTooLargeError,
            "SQL result is too large to preview",
        ),
        (
            WorkerErrorResponse(code="unknown_result"),
            UnknownSqlSnapshotError,
            "SQL result expired; run the query again",
        ),
        (
            WorkerErrorResponse(code="response_too_large"),
            WorkerOutputTooLargeError,
            "Worker response exceeds the byte limit",
        ),
        (
            WorkerErrorResponse(code="invalid_workbook"),
            WorkerProcessError,
            "Row worker returned an invalid workbook failure",
        ),
    ],
    ids=["sql", "workbook", "source", "result-size", "expired-result", "response-size", "missing-workbook-detail"],
)
def test_failure_response_preserves_error_and_keeps_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: WorkerErrorResponse,
    expected: type[Exception],
    message: str,
) -> None:
    session, stop = _session(tmp_path, monkeypatch, failure.model_dump_json().encode())

    async def exercise() -> None:
        with pytest.raises(expected) as raised:
            await session.fetch_schema()
        assert str(raised.value) == message
        assert isinstance(raised.value.__cause__, ValidationError)
        stop.assert_not_awaited()

    asyncio.run(exercise())


def test_unparseable_response_stops_the_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    session, stop = _session(tmp_path, monkeypatch, b"not JSON")

    async def exercise() -> None:
        with pytest.raises(WorkerProcessError, match="invalid block"):
            await session.fetch_schema()
        stop.assert_awaited_once()

    asyncio.run(exercise())


def _session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, response: bytes
) -> tuple[ContainerWorkerSession, AsyncMock]:
    source = tmp_path / "source.parquet"
    source.write_bytes(b"example")
    session = ContainerWorkerSession(source, image="worker:test")
    session._ready = True
    monkeypatch.setattr(session, "_write_line", AsyncMock())
    monkeypatch.setattr(session, "_read_line", AsyncMock(return_value=response))
    stop = AsyncMock()
    monkeypatch.setattr(session, "_stop", stop)
    return session, stop
