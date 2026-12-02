"""Check typed HTTP exchange with the private worker supervisor."""

import asyncio
import traceback
from base64 import b64encode
from collections.abc import Awaitable, Callable
from unittest.mock import Mock

import httpx2
import pytest
from fastapi import FastAPI, Header, Response
from pydantic import BaseModel

from rowside.domain.excel_export import ExcelExportError, ExcelExportReason
from rowside.domain.query_errors import InvalidSqlError, SqlSnapshotTooLargeError, UnknownSqlSnapshotError
from rowside.domain.query_request import QueryRowRequest
from rowside.domain.query_session import (
    QueryApplyRequest,
    SnapshotExportRequest,
    SnapshotRowRequest,
    SnapshotValuesRequest,
)
from rowside.domain.source_reader import CsvReader, ParquetReader
from rowside.domain.workbook import WorkbookPreviewRequest, WorkbookSelection
from rowside.domain.worker_limits import MIB, WorkerLimits
from rowside.worker.errors import (
    SupervisorOpenRejectedError,
    SupervisorSourceRejectedError,
    UnknownSupervisorSessionError,
    WorkerOutputTooLargeError,
    WorkerProcessError,
    WorkerTimeoutError,
)
from rowside.worker.supervisor.client import SupervisorHttpClient
from rowside.worker.supervisor.models import OpenWorkerRequest


def test_client_sends_private_token_and_validates_query_responses() -> None:
    app = FastAPI()
    seen: list[tuple[str, str | None]] = []
    session_id = "a" * 32
    block: dict[str, object] = {
        "columns": [{"name": "value", "data_type": "BIGINT"}],
        "rows": [[1]],
        "start_row": 0,
        "end_of_result": True,
    }

    @app.post("/internal/workers")
    async def open_worker(
        request: OpenWorkerRequest, authorization: str | None = Header(default=None)
    ) -> dict[str, str]:
        assert request.reader == CsvReader()
        seen.append(("open", authorization))
        return {"session_id": session_id}

    @app.get("/internal/workers/{worker_id}/schema")
    async def schema(worker_id: str) -> dict[str, object]:
        seen.append(("schema", worker_id))
        return {"columns": [{"name": "value", "data_type": "BIGINT"}]}

    @app.post("/internal/workers/{worker_id}/query/run")
    async def run(worker_id: str) -> dict[str, object]:
        seen.append(("run", worker_id))
        return {
            "result_id": "0" * 32,
            "block": block,
        }

    @app.post("/internal/workers/{worker_id}/query/rows")
    async def rows(worker_id: str) -> dict[str, object]:
        seen.append(("rows", worker_id))
        return block

    @app.post("/internal/workers/{worker_id}/query/apply")
    async def apply(worker_id: str, request: QueryApplyRequest) -> dict[str, object]:
        assert request.sql == "SELECT 1"
        assert request.workbook is None
        seen.append(("apply", worker_id))
        return {"result_id": "0" * 32, "block": block, "dataset": None}

    @app.post("/internal/workers/{worker_id}/query/json")
    async def json_rows(worker_id: str) -> dict[str, object]:
        seen.append(("json", worker_id))
        return {"records": ['{"value":1}'], "start_row": 0, "end_of_result": True}

    @app.post("/internal/workers/{worker_id}/query/export/{format}")
    async def export(worker_id: str, format: str, request: SnapshotExportRequest) -> dict[str, str]:
        assert request.result_id == "0" * 32
        seen.append((format, worker_id))
        content = b"value\r\n1\r\n" if format == "csv" else b"PAR1fakePAR1"
        return {"content": b64encode(content).decode("ascii")}

    @app.post("/internal/workers/{worker_id}/query/values")
    async def values(worker_id: str) -> dict[str, object]:
        seen.append(("values", worker_id))
        return {"kind": "too_many"}

    @app.delete("/internal/workers/{worker_id}")
    async def close(worker_id: str) -> Response:
        seen.append(("close", worker_id))
        return Response(status_code=204)

    client = SupervisorHttpClient("http://127.0.0.1:9009", api_token="s" * 32, transport=httpx2.ASGITransport(app=app))

    async def exercise() -> None:
        opened = await client.open("b" * 32, CsvReader())
        assert opened == session_id
        assert (await client.fetch_schema(opened)).columns[0].name == "value"
        run_result = await client.run_query(opened, QueryRowRequest(sql="SELECT 1", start_row=0, end_row=1))
        assert run_result.block.rows == ((1,),)
        applied = await client.apply_query(opened, QueryApplyRequest(sql="SELECT 1", start_row=0, end_row=1))
        assert applied.block.rows == ((1,),)
        assert applied.dataset is None
        row_request = SnapshotRowRequest(result_id="0" * 32, start_row=0, end_row=1)
        assert (await client.fetch_query_rows(opened, row_request)).rows == ((1,),)
        assert (await client.fetch_query_json(opened, row_request)).records == ('{"value":1}',)
        assert (
            await client.fetch_query_export(opened, "csv", SnapshotExportRequest(result_id="0" * 32))
        ).content == b"value\r\n1\r\n"
        assert (
            await client.fetch_query_export(opened, "parquet", SnapshotExportRequest(result_id="0" * 32))
        ).content == b"PAR1fakePAR1"
        values_request = SnapshotValuesRequest(result_id="0" * 32, column="value")
        assert (await client.fetch_query_values(opened, values_request)).kind == "too_many"
        await client.close(opened)
        await client.aclose()

    asyncio.run(exercise())

    assert seen == [
        ("open", f"Bearer {'s' * 32}"),
        ("schema", session_id),
        ("run", session_id),
        ("apply", session_id),
        ("rows", session_id),
        ("json", session_id),
        ("csv", session_id),
        ("parquet", session_id),
        ("values", session_id),
        ("close", session_id),
    ]


def test_client_accepts_an_export_above_the_old_transport_limit() -> None:
    app = FastAPI()
    payload = b"x" * (19 * MIB)

    @app.post("/internal/workers/{worker_id}/query/export/{format}")
    async def large_export(worker_id: str, format: str) -> dict[str, str]:
        return {"content": b64encode(payload).decode("ascii")}

    client = SupervisorHttpClient(
        "http://127.0.0.1:9009",
        api_token="s" * 32,
        transport=httpx2.ASGITransport(app=app),
    )

    async def exercise() -> None:
        result = await client.fetch_query_export("a" * 32, "csv", SnapshotExportRequest(result_id="0" * 32))
        assert result.content == payload
        await client.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("status", "code", "error"),
    [
        (410, "unknown_session", UnknownSupervisorSessionError),
        (410, "unknown_result", UnknownSqlSnapshotError),
        (422, "invalid_sql", InvalidSqlError),
    ],
)
def test_client_maps_supervisor_failures(status: int, code: str, error: type[Exception]) -> None:
    app = FastAPI()

    @app.get("/internal/workers/{worker_id}/schema")
    async def fail(worker_id: str) -> Response:
        return Response(status_code=status, content=f'{{"code":"{code}"}}')

    client = SupervisorHttpClient("http://127.0.0.1:9009", api_token="s" * 32, transport=httpx2.ASGITransport(app=app))

    async def exercise() -> None:
        with pytest.raises(error):
            await client.fetch_schema("a" * 32)
        await client.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("reason", list(ExcelExportReason))
def test_client_preserves_excel_export_reason(reason: ExcelExportReason) -> None:
    app = FastAPI()
    expected = ExcelExportError(reason)

    @app.post("/internal/workers/{worker_id}/query/export/xlsx")
    async def fail(worker_id: str) -> Response:
        return Response(
            status_code=expected.status_code,
            content=f'{{"code":"excel_export_rejected","reason":"{reason.value}"}}',
            media_type="application/json",
        )

    client = SupervisorHttpClient("http://127.0.0.1:9009", api_token="s" * 32, transport=httpx2.ASGITransport(app=app))

    async def exercise() -> None:
        with pytest.raises(ExcelExportError) as raised:
            await client.fetch_query_export("a" * 32, "xlsx", SnapshotExportRequest(result_id="0" * 32))
        assert raised.value.reason is reason
        assert raised.value.status_code == expected.status_code
        await client.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("status, error", [(413, SqlSnapshotTooLargeError), (422, InvalidSqlError)])
def test_client_sanitizes_malformed_excel_export_reason(status: int, error: type[Exception]) -> None:
    app = FastAPI()

    @app.post("/internal/workers/{worker_id}/query/export/xlsx")
    async def fail(worker_id: str) -> Response:
        return Response(
            status_code=status,
            content='{"code":"excel_export_rejected","reason":"private-path-and-token"}',
        )

    client = SupervisorHttpClient("http://127.0.0.1:9009", api_token="s" * 32, transport=httpx2.ASGITransport(app=app))

    async def exercise() -> None:
        with pytest.raises(error) as raised:
            await client.fetch_query_export("a" * 32, "xlsx", SnapshotExportRequest(result_id="0" * 32))
        assert not isinstance(raised.value, ExcelExportError)
        assert "private-path-and-token" not in str(raised.value)
        await client.aclose()

    asyncio.run(exercise())


def test_client_rejects_oversized_internal_response(monkeypatch: pytest.MonkeyPatch) -> None:
    app = FastAPI()

    @app.get("/internal/workers/{worker_id}/schema")
    async def oversized(worker_id: str) -> Response:
        return Response(content=b"x" * 33)

    client = SupervisorHttpClient("http://127.0.0.1:9009", api_token="s" * 32, transport=httpx2.ASGITransport(app=app))
    monkeypatch.setattr(client, "_max_response_bytes", 32)

    async def exercise() -> None:
        with pytest.raises(WorkerOutputTooLargeError):
            await client.fetch_schema("a" * 32)
        await client.aclose()

    asyncio.run(exercise())


def test_rejected_open_is_distinct_from_an_ambiguous_connection_failure() -> None:
    app = FastAPI()

    @app.post("/internal/workers")
    async def reject() -> Response:
        return Response(status_code=503)

    client = SupervisorHttpClient("http://127.0.0.1:9009", api_token="s" * 32, transport=httpx2.ASGITransport(app=app))

    async def exercise() -> None:
        with pytest.raises(SupervisorOpenRejectedError):
            await client.open("a" * 32, ParquetReader())
        await client.aclose()

    asyncio.run(exercise())


def test_invalid_file_is_distinct_from_supervisor_capacity() -> None:
    app = FastAPI()

    @app.post("/internal/workers")
    async def reject() -> Response:
        return Response(status_code=415)

    client = SupervisorHttpClient("http://127.0.0.1:9009", api_token="s" * 32, transport=httpx2.ASGITransport(app=app))

    async def exercise() -> None:
        with pytest.raises(SupervisorSourceRejectedError):
            await client.open("a" * 32, CsvReader())
        await client.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "url", ["http://supervisor.example:9009", "https://127.0.0.1:9009", "http://127.0.0.1:9009/path"]
)
def test_client_requires_a_plain_loopback_url(url: str) -> None:
    with pytest.raises(ValueError, match="loopback"):
        SupervisorHttpClient(url, api_token="s" * 32)


def test_internal_token_ignores_environment_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    constructor = Mock()
    monkeypatch.setattr("rowside.worker.supervisor.client.httpx2.AsyncClient", constructor)
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:8080")

    SupervisorHttpClient("http://127.0.0.1:9009", api_token="s" * 32)

    assert constructor.call_args.kwargs["trust_env"] is False


def test_http_read_deadlines_allow_each_operation_and_transport_margin() -> None:
    seen: list[float] = []

    async def reject(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.extensions["timeout"]["read"])
        return httpx2.Response(422, json={"detail": "Synthetic rejection after recording the request"})

    client = SupervisorHttpClient(
        "http://127.0.0.1:9009",
        api_token="s" * 32,
        limits=WorkerLimits(export_timeout_seconds=180),
        transport=httpx2.MockTransport(reject),
    )

    async def exercise() -> None:
        session_id = "a" * 32
        operations: list[Callable[[], Awaitable[BaseModel]]] = [
            lambda: client.fetch_schema(session_id),
            lambda: client.workbook_catalog(session_id),
            lambda: client.workbook_preview(session_id, WorkbookPreviewRequest(sheet_id="1")),
            lambda: client.workbook_import(session_id, WorkbookSelection(sheet_id="1", table_name="Orders")),
            lambda: client.workbook_inspect(session_id, WorkbookSelection(sheet_id="1", table_name="Orders")),
            lambda: client.apply_query(session_id, QueryApplyRequest(sql="SELECT 1", start_row=0, end_row=1)),
            lambda: client.apply_query(
                session_id,
                QueryApplyRequest(
                    sql="SELECT 1",
                    workbook=WorkbookSelection(sheet_id="1", table_name="Orders"),
                    start_row=0,
                    end_row=1,
                ),
            ),
            lambda: client.fetch_query_export(session_id, "csv", SnapshotExportRequest(result_id="a" * 32)),
        ]
        try:
            for operation in operations:
                with pytest.raises(InvalidSqlError):
                    await operation()
        finally:
            await client.aclose()

    asyncio.run(exercise())
    assert seen == [35, 40, 40, 90, 90, 35, 95, 210]


@pytest.mark.parametrize("status", [301, 307])
def test_redirect_does_not_confirm_worker_deletion(status: int) -> None:
    async def exercise() -> None:
        client = SupervisorHttpClient(
            "http://127.0.0.1:9009",
            api_token="s" * 32,
            transport=httpx2.MockTransport(lambda _request: httpx2.Response(status)),
        )
        try:
            with pytest.raises(WorkerProcessError):
                await client.close("a" * 32)
        finally:
            await client.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("operation", ["schema", "values", "expiry"])
def test_invalid_response_does_not_escape_in_traceback(operation: str) -> None:
    async def exercise() -> None:
        client = SupervisorHttpClient(
            "http://127.0.0.1:9009",
            api_token="s" * 32,
            transport=httpx2.MockTransport(
                lambda _request: httpx2.Response(
                    410 if operation == "expiry" else 200,
                    json={"columns": "response-sentinel", "kind": "response-sentinel", "code": "response-sentinel"},
                )
            ),
        )
        try:
            with pytest.raises(WorkerProcessError) as raised:
                if operation == "values":
                    await client.fetch_query_values("a" * 32, SnapshotValuesRequest(result_id="b" * 32, column="x"))
                else:
                    await client.fetch_schema("a" * 32)
            assert "response-sentinel" not in "".join(traceback.format_exception(raised.value))
        finally:
            await client.aclose()

    asyncio.run(exercise())


def test_total_deadline_bounds_a_transport_that_does_not_finish(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("rowside.worker.supervisor.client.DEFAULT_TIMEOUT_SECONDS", 0.02)
    monkeypatch.setattr("rowside.worker.supervisor.client.TRANSPORT_MARGIN_SECONDS", 0)

    async def respond(_request: httpx2.Request) -> httpx2.Response:
        await asyncio.Event().wait()
        raise AssertionError("Request should have timed out")

    async def exercise() -> None:
        client = SupervisorHttpClient(
            "http://127.0.0.1:9009", api_token="s" * 32, transport=httpx2.MockTransport(respond)
        )
        try:
            with pytest.raises(WorkerTimeoutError):
                await asyncio.wait_for(client.fetch_schema("a" * 32), 0.5)
        finally:
            await client.aclose()

    asyncio.run(exercise())


def test_dataset_id_is_encoded_as_one_query_parameter() -> None:
    async def exercise() -> None:
        dataset_id = "invalid&other=value#fragment"
        seen: list[list[tuple[str, str]]] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            seen.append(request.url.params.multi_items())
            assert not request.url.fragment
            return httpx2.Response(422)

        client = SupervisorHttpClient(
            "http://127.0.0.1:9009", api_token="s" * 32, transport=httpx2.MockTransport(respond)
        )
        try:
            with pytest.raises(InvalidSqlError):
                await client.fetch_schema("a" * 32, dataset_id=dataset_id)
            assert seen == [[("dataset_id", dataset_id)]]
        finally:
            await client.aclose()

    asyncio.run(exercise())
