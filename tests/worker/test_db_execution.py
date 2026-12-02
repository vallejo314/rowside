"""Preserve shared and driver-specific database worker responses."""

from threading import RLock
from types import SimpleNamespace

import psycopg
import pymysql
import pytest

from rowside.domain.db_query import (
    DatabaseAccessDeniedError,
    DatabaseQueryInterruptedError,
    DatabaseSourceUnavailableError,
)
from rowside.domain.excel_export import ExcelExportError, ExcelExportReason
from rowside.domain.query_errors import (
    InvalidSqlError,
    RowBlockTooLargeError,
    SqlSnapshotTooLargeError,
    UnknownSqlSnapshotError,
)
from rowside.domain.query_session import SnapshotExportResult
from rowside.worker.db_protocol import DatabaseOperationResult, DatabaseWorkerRequest
from rowside.worker.pg_engine import PgWorkerEngine
from rowside.worker.starrocks_engine import StarRocksWorkerEngine

type Engine = PgWorkerEngine | StarRocksWorkerEngine
type EngineType = type[PgWorkerEngine] | type[StarRocksWorkerEngine]

REQUEST = DatabaseWorkerRequest(request_id="a" * 32, owner="owner", viewer_key="viewer", operation="metadata")


@pytest.mark.parametrize("engine_type", [PgWorkerEngine, StarRocksWorkerEngine])
@pytest.mark.parametrize(
    ("error", "code", "detail"),
    [
        (InvalidSqlError("private SQL"), "invalid_sql", "Query is invalid or disallowed"),
        (SqlSnapshotTooLargeError("Snapshot budget"), "result_too_large", "Snapshot budget"),
        (RowBlockTooLargeError("Page budget"), "result_too_large", "Page budget"),
        (
            ExcelExportError(ExcelExportReason.RESOURCES),
            "result_too_large",
            "Excel export exceeded the worker's file or scratch limits. Narrow the query or use CSV or Parquet.",
        ),
        (UnknownSqlSnapshotError("private result"), "expired_result", "Result expired; run the query again"),
        (DatabaseAccessDeniedError("private object"), "access_denied", "Reader role cannot access this object"),
        (DatabaseQueryInterruptedError("private query"), "timeout", "Query deadline exceeded"),
    ],
)
def test_domain_error_responses(
    engine_type: EngineType, error: Exception, code: str, detail: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _engine(engine_type, monkeypatch)

    def operation(_request: DatabaseWorkerRequest) -> DatabaseOperationResult:
        raise error

    monkeypatch.setattr(engine, "_operation", operation)
    response = engine._execute(REQUEST)
    assert response.request_id == REQUEST.request_id
    assert response.result is None
    assert (response.error, response.detail) == (code, detail)


@pytest.mark.parametrize(
    ("engine_type", "error", "code", "detail"),
    [
        (
            PgWorkerEngine,
            DatabaseSourceUnavailableError("private host"),
            "source_unavailable",
            "Database is unavailable",
        ),
        (
            StarRocksWorkerEngine,
            DatabaseSourceUnavailableError("private host"),
            "source_unavailable",
            "StarRocks is unavailable",
        ),
        (PgWorkerEngine, psycopg.Error("private query"), "source_unavailable", "Database read failed"),
        (StarRocksWorkerEngine, pymysql.Error("private query"), "invalid_sql", "StarRocks read failed"),
        (PgWorkerEngine, psycopg.errors.QueryCanceled("private query"), "timeout", "Query deadline exceeded"),
        (
            PgWorkerEngine,
            psycopg.errors.InsufficientPrivilege("private object"),
            "access_denied",
            "Reader role cannot access this object",
        ),
    ],
)
def test_driver_specific_responses(
    engine_type: EngineType, error: Exception, code: str, detail: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _engine(engine_type, monkeypatch)

    def operation(_request: DatabaseWorkerRequest) -> DatabaseOperationResult:
        raise error

    monkeypatch.setattr(engine, "_operation", operation)
    response = engine._execute(REQUEST)
    assert (response.error, response.detail) == (code, detail)


@pytest.mark.parametrize("engine_type", [PgWorkerEngine, StarRocksWorkerEngine])
def test_success_serializes_model_for_the_wire(engine_type: EngineType, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine(engine_type, monkeypatch)
    monkeypatch.setattr(engine, "_operation", lambda _request: SnapshotExportResult.from_bytes(b"csv\n"))
    response = engine._execute(REQUEST)
    assert response.model_dump() == {
        "request_id": REQUEST.request_id,
        "result": {"content": "Y3N2Cg=="},
        "error": None,
        "detail": None,
    }


@pytest.mark.parametrize("engine_type", [PgWorkerEngine, StarRocksWorkerEngine])
def test_cancelled_request_does_not_execute(engine_type: EngineType, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine(engine_type, monkeypatch, cancelled=True)

    def operation(_request: DatabaseWorkerRequest) -> DatabaseOperationResult:
        pytest.fail("Cancelled request executed")

    monkeypatch.setattr(engine, "_operation", operation)
    response = engine._execute(REQUEST)
    assert response.request_id == REQUEST.request_id
    assert response.error == "cancelled"


def _engine(engine_type: EngineType, monkeypatch: pytest.MonkeyPatch, *, cancelled: bool = False) -> Engine:
    """Supply only execution state, without starting a pool or executor."""
    engine = engine_type.__new__(engine_type)
    monkeypatch.setattr(engine, "_lock", RLock(), raising=False)
    monkeypatch.setattr(engine, "_active", {REQUEST.request_id: SimpleNamespace(cancelled=cancelled)}, raising=False)
    return engine
