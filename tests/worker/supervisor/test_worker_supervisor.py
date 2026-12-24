"""Check private source validation, capacity, and worker cleanup."""

import asyncio
import os
from pathlib import Path
from typing import Self
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from rowside.domain.excel_export import ExcelExportError, ExcelExportReason
from rowside.domain.export import ExportFormat
from rowside.domain.query_errors import UnknownSqlSnapshotError
from rowside.domain.query_request import QueryRowRequest
from rowside.domain.query_session import (
    QueryApplyRequest,
    QueryApplyResult,
    QueryRunResult,
    SnapshotExportRequest,
    SnapshotExportResult,
    SnapshotJsonPage,
    SnapshotRowRequest,
    SnapshotValuesRequest,
)
from rowside.domain.row_block import RowBlock
from rowside.domain.schema import ResultSchema
from rowside.domain.source_reader import CsvReader, FileReader, ParquetReader
from rowside.domain.string_filter import TooManyValues, ValueOptionsResult
from rowside.domain.workbook import (
    WorkbookCatalog,
    WorkbookDataset,
    WorkbookInspection,
    WorkbookPreview,
    WorkbookPreviewRequest,
    WorkbookSelection,
)
from rowside.domain.worker_limits import WorkerLimits
from rowside.worker.container.runner import ContainerWorkerSession
from rowside.worker.errors import (
    InvalidSourceError,
    SupervisorCapacityError,
    UnknownSupervisorSessionError,
    WorkerTimeoutError,
)
from rowside.worker.supervisor import manager as supervisor_manager
from rowside.worker.supervisor.api import create_supervisor_app
from rowside.worker.supervisor.manager import WorkerSupervisor
from tests.factories.row_block import EmptyRowBlockFactory


class _FakeWorker:
    def __init__(self, path: Path, reader: FileReader) -> None:
        self.path = path
        self.reader = reader
        self.closed = False
        self.started = False
        self.fail_close = False

    @property
    def is_running(self) -> bool:
        return self.started and not self.closed

    async def start(self) -> Self:
        self.started = True
        return self

    async def fetch_schema(self, *, dataset_id: str | None = None) -> ResultSchema:
        return ResultSchema(columns=())

    async def workbook_catalog(self) -> WorkbookCatalog:
        raise AssertionError("This fixture is not an Excel workbook")

    async def workbook_preview(self, request: WorkbookPreviewRequest) -> WorkbookPreview:
        raise AssertionError("This fixture is not an Excel workbook")

    async def workbook_inspect(self, request: WorkbookSelection) -> WorkbookInspection:
        raise AssertionError("This fixture is not an Excel workbook")

    async def workbook_import(self, request: WorkbookSelection) -> WorkbookDataset:
        raise AssertionError("This fixture is not an Excel workbook")

    async def apply_query(self, request: QueryApplyRequest) -> QueryApplyResult:
        return QueryApplyResult(
            result_id="0" * 32,
            block=EmptyRowBlockFactory.build(start_row=request.start_row),
        )

    async def run_query(self, request: QueryRowRequest) -> QueryRunResult:
        return QueryRunResult(
            result_id="0" * 32,
            block=EmptyRowBlockFactory.build(start_row=request.start_row),
        )

    async def fetch_query_rows(self, request: SnapshotRowRequest) -> RowBlock:
        return EmptyRowBlockFactory.build(start_row=request.start_row)

    async def fetch_query_json(self, request: SnapshotRowRequest) -> SnapshotJsonPage:
        return SnapshotJsonPage(records=(), start_row=request.start_row, end_of_result=True)

    async def fetch_query_export(self, format: ExportFormat, request: SnapshotExportRequest) -> SnapshotExportResult:
        content = b"value\r\n1\r\n" if format == "csv" else b"PAR1fakePAR1"
        return SnapshotExportResult.from_bytes(content)

    async def fetch_query_values(self, request: SnapshotValuesRequest) -> ValueOptionsResult:
        return TooManyValues()

    async def close(self) -> None:
        if self.fail_close:
            raise RuntimeError("Docker unavailable")
        self.closed = True


class _MissingResultWorker(_FakeWorker):
    async def fetch_query_rows(self, request: SnapshotRowRequest) -> RowBlock:
        raise UnknownSqlSnapshotError("result expired")


def test_supervisor_runs_one_worker_and_removes_its_private_file(tmp_path: Path) -> None:
    source_key = "a" * 32
    source = _source(tmp_path, source_key)
    workers: list[_FakeWorker] = []

    def make_worker(path: Path, reader: FileReader) -> _FakeWorker:
        worker = _FakeWorker(path, reader)
        workers.append(worker)
        return worker

    supervisor = WorkerSupervisor(tmp_path, worker_factory=make_worker)

    async def exercise() -> None:
        session_id = await supervisor.open(source_key, ParquetReader())
        assert await supervisor.open(source_key, ParquetReader()) == session_id
        with pytest.raises(ValueError, match="reader changed"):
            await supervisor.open(source_key, CsvReader())
        assert await supervisor.fetch_schema(session_id) == ResultSchema(columns=())
        result = await supervisor.run_query(session_id, QueryRowRequest(sql="SELECT 1", start_row=0, end_row=1))
        assert result.result_id == "0" * 32
        await supervisor.close(session_id)
        with pytest.raises(UnknownSupervisorSessionError):
            await supervisor.fetch_schema(session_id)

    asyncio.run(exercise())

    assert workers[0].path == source.resolve()
    assert len(workers) == 1
    assert workers[0].closed
    assert not source.parent.exists()


def test_supervisor_preserves_live_worker_at_capacity(tmp_path: Path) -> None:
    first_key, second_key = "a" * 32, "b" * 32
    first_source = _source(tmp_path, first_key)
    second_source = _source(tmp_path, second_key)
    supervisor = WorkerSupervisor(tmp_path, max_workers=1, worker_factory=_FakeWorker)

    async def exercise() -> None:
        session_id = await supervisor.open(first_key, ParquetReader())
        with pytest.raises(SupervisorCapacityError):
            await supervisor.open(second_key, ParquetReader())
        assert await supervisor.fetch_schema(session_id) == ResultSchema(columns=())
        await supervisor.close_all()

    asyncio.run(exercise())

    assert not first_source.exists()
    assert second_source.exists()


def test_private_supervisor_api_requires_its_own_token(tmp_path: Path) -> None:
    key = "a" * 32
    source = _source(tmp_path, key)
    supervisor = WorkerSupervisor(tmp_path, worker_factory=_FakeWorker)
    app = create_supervisor_app(supervisor, api_token="s" * 32)
    headers = {"Authorization": f"Bearer {'s' * 32}"}

    with TestClient(app) as client:
        payload = {"source_key": key, "reader": {"format": "parquet"}}
        assert client.post("/internal/workers", json=payload).status_code == 401
        opened = client.post("/internal/workers", json=payload, headers=headers)
        assert opened.status_code == 200
        session_id = opened.json()["session_id"]
        assert client.get(f"/internal/workers/{session_id}/schema", headers=headers).json() == {"columns": []}
        run = client.post(
            f"/internal/workers/{session_id}/query/run",
            json={"sql": "SELECT 1", "start_row": 0, "end_row": 1},
            headers=headers,
        )
        assert run.status_code == 200
        assert run.json()["result_id"] == "0" * 32
        apply_path = f"/internal/workers/{session_id}/query/apply"
        apply_payload = {"sql": "SELECT 1", "start_row": 0, "end_row": 1}
        assert client.post(apply_path, json=apply_payload).status_code == 401
        applied = client.post(apply_path, json=apply_payload, headers=headers)
        assert applied.status_code == 200
        assert applied.json()["result_id"] == "0" * 32
        assert applied.json()["dataset"] is None
        json_page = client.post(
            f"/internal/workers/{session_id}/query/json",
            json={"result_id": "0" * 32, "start_row": 0, "end_row": 1},
            headers=headers,
        )
        assert json_page.json() == {"records": [], "start_row": 0, "end_of_result": True}
        export_path = f"/internal/workers/{session_id}/query/export"
        assert client.post(f"{export_path}/csv", json={"result_id": "0" * 32}).status_code == 401
        csv_export = client.post(
            f"{export_path}/csv",
            json={"result_id": "0" * 32},
            headers=headers,
        )
        assert csv_export.json() == SnapshotExportResult.from_bytes(b"value\r\n1\r\n").model_dump(mode="json")
        assert client.post(f"{export_path}/parquet", json={"result_id": "0" * 32}).status_code == 401
        parquet_export = client.post(
            f"{export_path}/parquet",
            json={"result_id": "0" * 32},
            headers=headers,
        )
        assert parquet_export.json() == SnapshotExportResult.from_bytes(b"PAR1fakePAR1").model_dump(mode="json")
        assert client.delete(f"/internal/workers/{session_id}", headers=headers).status_code == 204
        expired = client.get(f"/internal/workers/{session_id}/schema", headers=headers)
        assert expired.status_code == 410
        assert expired.json()["code"] == "unknown_session"

    assert not source.parent.exists()


def test_missing_result_has_a_distinct_internal_error_code(tmp_path: Path) -> None:
    key = "a" * 32
    _source(tmp_path, key)
    supervisor = WorkerSupervisor(tmp_path, worker_factory=_MissingResultWorker)
    app = create_supervisor_app(supervisor, api_token="s" * 32)
    headers = {"Authorization": f"Bearer {'s' * 32}"}

    with TestClient(app) as client:
        session_id = client.post(
            "/internal/workers", json={"source_key": key, "reader": {"format": "parquet"}}, headers=headers
        ).json()["session_id"]
        expired = client.post(
            f"/internal/workers/{session_id}/query/rows",
            json={"result_id": "0" * 32, "start_row": 0, "end_row": 1},
            headers=headers,
        )
        assert expired.status_code == 410
        assert expired.json()["code"] == "unknown_result"
        assert client.get(f"/internal/workers/{session_id}/schema", headers=headers).status_code == 200


@pytest.mark.parametrize(
    ("reason", "status"),
    [
        (ExcelExportReason.CELL_COUNT, 413),
        (ExcelExportReason.CONTENT_SIZE, 413),
        (ExcelExportReason.RESOURCES, 413),
        (ExcelExportReason.CELL_LENGTH, 422),
        (ExcelExportReason.HEADER, 422),
        (ExcelExportReason.CHARACTERS, 422),
        (ExcelExportReason.DIMENSIONS, 422),
    ],
)
def test_private_api_preserves_excel_failure_and_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: ExcelExportReason, status: int
) -> None:
    key = "a" * 32
    _source(tmp_path, key)

    async def fail(self: _FakeWorker, format: ExportFormat, request: SnapshotExportRequest) -> SnapshotExportResult:
        assert format == "xlsx"
        raise ExcelExportError(reason)

    monkeypatch.setattr(_FakeWorker, "fetch_query_export", fail)
    supervisor = WorkerSupervisor(tmp_path, worker_factory=_FakeWorker)
    headers = {"Authorization": f"Bearer {'s' * 32}"}
    with TestClient(create_supervisor_app(supervisor, api_token="s" * 32)) as client:
        session_id = client.post(
            "/internal/workers", json={"source_key": key, "reader": {"format": "parquet"}}, headers=headers
        ).json()["session_id"]
        response = client.post(
            f"/internal/workers/{session_id}/query/export/xlsx", json={"result_id": "0" * 32}, headers=headers
        )
        assert response.status_code == status
        assert response.json() == {"code": "excel_export_rejected", "reason": reason.value}
        assert client.get(f"/internal/workers/{session_id}/schema", headers=headers).status_code == 200


def test_unreadable_csv_returns_a_file_error_from_the_private_api(tmp_path: Path) -> None:
    key = "a" * 32
    _source(tmp_path, key)

    def reject(_path: Path, _reader: FileReader) -> _FakeWorker:
        raise InvalidSourceError("CSV parse failed")

    supervisor = WorkerSupervisor(tmp_path, worker_factory=reject)
    app = create_supervisor_app(supervisor, api_token="s" * 32)

    with TestClient(app) as client:
        response = client.post(
            "/internal/workers",
            json={"source_key": key, "reader": {"format": "csv"}},
            headers={"Authorization": f"Bearer {'s' * 32}"},
        )

    assert response.status_code == 415
    assert response.json() == {"detail": "File cannot be previewed"}


def test_idle_worker_expires_before_another_is_admitted(tmp_path: Path) -> None:
    first_key, second_key = "a" * 32, "b" * 32
    first_source = _source(tmp_path, first_key)
    second_source = _source(tmp_path, second_key)
    clock = [0.0]
    supervisor = WorkerSupervisor(
        tmp_path, max_workers=1, idle_seconds=10, worker_factory=_FakeWorker, clock=lambda: clock[0]
    )

    async def exercise() -> None:
        old_session = await supervisor.open(first_key, ParquetReader())
        clock[0] = 11.0
        await supervisor.reap_idle()
        new_session = await supervisor.open(second_key, ParquetReader())
        with pytest.raises(UnknownSupervisorSessionError):
            await supervisor.fetch_schema(old_session)
        await supervisor.close(new_session)

    asyncio.run(exercise())

    assert not first_source.exists()
    assert not second_source.exists()


def test_shutdown_attempts_every_worker_after_one_close_failure(tmp_path: Path) -> None:
    first = _source(tmp_path, "a" * 32)
    second = _source(tmp_path, "b" * 32)
    workers: list[_FakeWorker] = []

    def make_worker(path: Path, reader: FileReader) -> _FakeWorker:
        worker = _FakeWorker(path, reader)
        workers.append(worker)
        return worker

    supervisor = WorkerSupervisor(tmp_path, worker_factory=make_worker)

    async def exercise() -> None:
        first_id = await supervisor.open("a" * 32, ParquetReader())
        await supervisor.open("b" * 32, ParquetReader())
        workers[0].fail_close = True
        await supervisor.close_all()
        assert first.exists()
        assert not second.exists()
        workers[0].fail_close = False
        await supervisor.close(first_id)

    asyncio.run(exercise())
    assert not first.exists()


def test_reaper_removes_only_old_unowned_private_copies(tmp_path: Path) -> None:
    old = _source(tmp_path, "a" * 32)
    fresh = _source(tmp_path, "b" * 32)
    live = _source(tmp_path, "c" * 32)
    old_time = 1000.0
    os.utime(old, (old_time, old_time))
    os.utime(old.parent, (old_time, old_time))
    os.utime(live, (old_time, old_time))
    os.utime(live.parent, (old_time, old_time))
    supervisor = WorkerSupervisor(tmp_path, worker_factory=_FakeWorker, wall_clock=lambda: 5000.0)

    async def exercise() -> None:
        session = await supervisor.open("c" * 32, ParquetReader())
        await supervisor.reap_idle()
        assert not old.exists()
        assert fresh.exists()
        assert live.exists()
        await supervisor.close(session)

    asyncio.run(exercise())


@pytest.mark.parametrize("source_key", ["../other", "a" * 31, "Z" * 32])
def test_supervisor_rejects_untrusted_source_keys(tmp_path: Path, source_key: str) -> None:
    supervisor = WorkerSupervisor(tmp_path, worker_factory=_FakeWorker)

    with pytest.raises(ValueError, match="source key"):
        asyncio.run(supervisor.open(source_key, ParquetReader()))


def test_workbook_deadline_includes_waiting_for_the_shared_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(supervisor_manager, "WORKBOOK_PREVIEW_TIMEOUT", 0.01)
    source = tmp_path / ("a" * 32) / "source"
    source.parent.mkdir()
    source.write_bytes(b"source")

    async def exercise() -> None:
        supervisor = WorkerSupervisor(tmp_path, worker_factory=_FakeWorker)
        session_id = await supervisor.open("a" * 32, ParquetReader())
        entry = await supervisor._get(session_id)
        await entry.lock.acquire()
        try:
            with pytest.raises(WorkerTimeoutError, match="deadline"):
                await supervisor.workbook_catalog(session_id)
        finally:
            entry.lock.release()
        assert (await supervisor.fetch_schema(session_id)).columns == ()
        await supervisor.close_all()

    asyncio.run(exercise())


@pytest.mark.parametrize("operation", ["schema", "run", "rows", "json", "values", "export"])
def test_query_deadlines_include_queue_time_without_dispatching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    monkeypatch.setattr(supervisor_manager, "DEFAULT_TIMEOUT_SECONDS", 0.01)
    _source(tmp_path, "a" * 32)
    worker = _FakeWorker(tmp_path / ("a" * 32) / "source", ParquetReader())
    supervisor = WorkerSupervisor(
        tmp_path, worker_factory=lambda _path, _reader: worker, limits=WorkerLimits(export_timeout_seconds=1)
    )
    methods = {
        "schema": "fetch_schema",
        "run": "run_query",
        "rows": "fetch_query_rows",
        "json": "fetch_query_json",
        "values": "fetch_query_values",
        "export": "fetch_query_export",
    }
    dispatched = AsyncMock(side_effect=AssertionError("Queued operation must not reach the worker"))
    monkeypatch.setattr(worker, methods[operation], dispatched)

    async def exercise() -> None:
        session_id = await supervisor.open("a" * 32, ParquetReader())
        entry = await supervisor._get(session_id)
        async with entry.lock:
            with pytest.raises(WorkerTimeoutError, match="deadline"):
                if operation == "schema":
                    await supervisor.fetch_schema(session_id)
                elif operation == "run":
                    await supervisor.run_query(session_id, QueryRowRequest(sql="SELECT 1", start_row=0, end_row=1))
                elif operation == "rows":
                    await supervisor.fetch_query_rows(
                        session_id, SnapshotRowRequest(result_id="a" * 32, start_row=0, end_row=1)
                    )
                elif operation == "json":
                    await supervisor.fetch_query_json(
                        session_id, SnapshotRowRequest(result_id="a" * 32, start_row=0, end_row=1)
                    )
                elif operation == "values":
                    await supervisor.fetch_query_values(
                        session_id, SnapshotValuesRequest(result_id="a" * 32, column="id")
                    )
                else:
                    await supervisor.fetch_query_export(session_id, "csv", SnapshotExportRequest(result_id="a" * 32))
        dispatched.assert_not_awaited()
        assert worker.is_running
        if operation == "schema":
            rows = await supervisor.fetch_query_rows(
                session_id, SnapshotRowRequest(result_id="b" * 32, start_row=0, end_row=1)
            )
            assert rows.rows == ()
        else:
            assert (await supervisor.fetch_schema(session_id)).columns == ()
        await supervisor.close_all()

    asyncio.run(exercise())


def test_export_outlasts_the_ordinary_budget_and_allows_subsequent_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(supervisor_manager, "DEFAULT_TIMEOUT_SECONDS", 0.01)
    _source(tmp_path, "a" * 32)
    worker = _FakeWorker(tmp_path / ("a" * 32) / "source", ParquetReader())
    began = asyncio.Event()
    release = asyncio.Event()

    async def export(_format: ExportFormat, _request: SnapshotExportRequest) -> SnapshotExportResult:
        began.set()
        await release.wait()
        return SnapshotExportResult.from_bytes(b"complete")

    monkeypatch.setattr(worker, "fetch_query_export", export)
    supervisor = WorkerSupervisor(
        tmp_path, worker_factory=lambda _path, _reader: worker, limits=WorkerLimits(export_timeout_seconds=1)
    )

    async def exercise() -> None:
        session_id = await supervisor.open("a" * 32, ParquetReader())
        pending = asyncio.create_task(
            supervisor.fetch_query_export(session_id, "csv", SnapshotExportRequest(result_id="a" * 32))
        )
        try:
            await asyncio.wait_for(began.wait(), 1)
            with pytest.raises(WorkerTimeoutError):
                await supervisor.fetch_schema(session_id)
            assert not pending.done()
            release.set()
            assert (await pending).content == b"complete"
            assert (await supervisor.fetch_schema(session_id)).columns == ()
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)
            await supervisor.close_all()

    asyncio.run(exercise())


def test_workbook_apply_query_outlasts_the_ordinary_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(supervisor_manager, "DEFAULT_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(supervisor_manager, "WORKBOOK_IMPORT_TIMEOUT", 1.0)
    _source(tmp_path, "a" * 32)
    worker = _FakeWorker(tmp_path / ("a" * 32) / "source", ParquetReader())
    began = asyncio.Event()
    release = asyncio.Event()

    async def apply_query(request: QueryApplyRequest) -> QueryApplyResult:
        began.set()
        await release.wait()
        return QueryApplyResult(
            result_id="1" * 32,
            block=EmptyRowBlockFactory.build(start_row=request.start_row),
        )

    monkeypatch.setattr(worker, "apply_query", apply_query)
    supervisor = WorkerSupervisor(tmp_path, worker_factory=lambda _path, _reader: worker)

    async def exercise() -> None:
        session_id = await supervisor.open("a" * 32, ParquetReader())
        workbook_request = QueryApplyRequest(
            sql="SELECT 1",
            start_row=0,
            end_row=1,
            workbook=WorkbookSelection(sheet_id="1", table_name="OrdersData"),
        )
        pending = asyncio.create_task(supervisor.apply_query(session_id, workbook_request))
        try:
            await asyncio.wait_for(began.wait(), 1)
            with pytest.raises(WorkerTimeoutError):
                await supervisor.fetch_schema(session_id)
            assert not pending.done()
            release.set()
            assert (await pending).result_id == "1" * 32
            release.clear()
            with pytest.raises(WorkerTimeoutError, match="deadline"):
                await asyncio.wait_for(
                    supervisor.apply_query(session_id, QueryApplyRequest(sql="SELECT 1", start_row=0, end_row=1)),
                    timeout=0.5,
                )
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)
            await supervisor.close_all()

    asyncio.run(exercise())


@pytest.mark.parametrize("cancel", [False, True], ids=["deadline", "cancellation"])
def test_dispatched_request_still_stops_its_worker_on_interruption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    monkeypatch.setattr(supervisor_manager, "DEFAULT_TIMEOUT_SECONDS", 0.01)
    source = _source(tmp_path, "a" * 32)
    worker = ContainerWorkerSession(source, image="synthetic:unused")
    worker._ready = True
    began = asyncio.Event()

    async def read() -> bytes:
        began.set()
        await asyncio.Event().wait()
        raise AssertionError("Interrupted reads must not complete")

    async def stop() -> None:
        worker._closed = True
        worker._ready = False

    stopped = AsyncMock(side_effect=stop)
    monkeypatch.setattr(worker, "start", AsyncMock(return_value=worker))
    monkeypatch.setattr(worker, "_write_line", AsyncMock())
    monkeypatch.setattr(worker, "_read_line", read)
    monkeypatch.setattr(worker, "_stop", stopped)
    supervisor = WorkerSupervisor(tmp_path, worker_factory=lambda _path, _reader: worker)

    async def exercise() -> None:
        session_id = await supervisor.open("a" * 32, ParquetReader())
        pending = asyncio.create_task(supervisor.fetch_schema(session_id))
        try:
            await asyncio.wait_for(began.wait(), 1)
            if cancel:
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
            else:
                with pytest.raises(WorkerTimeoutError):
                    await pending
            stopped.assert_awaited_once()
            assert not worker.is_running
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
            await supervisor.close_all()

    asyncio.run(exercise())


def _source(root: Path, key: str) -> Path:
    directory = root / key
    directory.mkdir()
    source = directory / "source"
    source.write_bytes(b"PAR1examplePAR1")
    return source
