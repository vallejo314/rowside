"""Exercise the example row API through HTTP and its response contract."""

from collections.abc import Iterator
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from slack_parquet_viewer.demo.fixture import write_example_parquet
from slack_parquet_viewer.demo.server import create_app
from slack_parquet_viewer.demo.session_manager import DemoSessionManager
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.row_request import RowRequest, SortKey
from slack_parquet_viewer.domain.schema import Column, ResultSchema
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.worker.runner import (
    RowWorkerSession,
    WorkerOutputTooLargeError,
    WorkerProcessError,
    WorkerTimeoutError,
)


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    path = write_example_parquet(tmp_path / "example-orders.parquet")
    with TestClient(create_app(path)) as example_client:
        yield example_client


def test_example_rows_are_sliced_with_ordered_schema_and_end_marker(client: TestClient) -> None:
    first = client.post("/api/example/rows", json={"start_row": 0, "end_row": 2})
    assert first.status_code == 200
    body = first.json()
    assert body["start_row"] == 0
    assert body["end_of_result"] is False
    assert [column["name"] for column in body["columns"]] == ["id", "status", "amount", "created_at", "note"]
    assert [row[0] for row in body["rows"]] == [1, 2]
    assert body["rows"][0][2:4] == ["19.75", "2026-09-29 12:30:00"]

    middle = client.post("/api/example/rows", json={"start_row": 50, "end_row": 100})
    assert middle.status_code == 200
    assert [row[0] for row in middle.json()["rows"]] == list(range(51, 101))
    assert middle.json()["end_of_result"] is False

    last = client.post("/api/example/rows", json={"start_row": 398, "end_row": 400})
    assert last.status_code == 200
    assert [row[0] for row in last.json()["rows"]] == [399, 400]
    assert last.json()["end_of_result"] is True

    beyond = client.post("/api/example/rows", json={"start_row": 400, "end_row": 402})
    assert beyond.status_code == 200
    assert beyond.json()["rows"] == []
    assert beyond.json()["end_of_result"] is True


def test_http_rows_reuse_and_close_one_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    sessions: list[RowWorkerSession] = []
    original_start = RowWorkerSession.start

    async def track_start(session: RowWorkerSession) -> RowWorkerSession:
        opened = await original_start(session)
        sessions.append(opened)
        return opened

    monkeypatch.setattr(RowWorkerSession, "start", track_start)
    with TestClient(create_app(path)) as client:
        assert client.get("/api/example/schema").status_code == 200
        assert client.get("/api/example/values", params={"column": "status"}).status_code == 200
        assert client.post("/api/example/rows", json={"start_row": 0, "end_row": 1}).status_code == 200
        assert client.post("/api/example/rows", json={"start_row": 1, "end_row": 2}).status_code == 200
        assert len(sessions) == 1
        assert sessions[0].is_running
    assert not sessions[0].is_running
    assert sessions[0]._process is not None and sessions[0]._process.returncode is not None


def test_invalid_ranges_are_rejected_at_the_http_boundary(client: TestClient) -> None:
    for start_row, end_row in ((-1, 2), (1, 1), (2, 1), (0, 201)):
        response = client.post("/api/example/rows", json={"start_row": start_row, "end_row": end_row})
        assert response.status_code == 422


def test_row_request_can_have_no_user_sort() -> None:
    request = RowRequest(start_row=0, end_row=1)
    assert request.sorts == ()


def test_row_request_is_independent_of_dataset_columns() -> None:
    request = RowRequest(
        start_row=0,
        end_row=1,
        sorts=(SortKey(column="another_dataset_column", direction="asc"),),
    )
    assert request.sorts[0].column == "another_dataset_column"


def test_other_parquet_columns_use_the_same_request_type(tmp_path: Path) -> None:
    path = tmp_path / "other.parquet"
    connection = duckdb.connect(":memory:")
    try:
        connection.sql(
            "SELECT * FROM (VALUES (1, 'Alpha'), (2, 'Bravo'), (3, 'Charlie')) AS sample(id, name)"
        ).write_parquet(str(path))
    finally:
        connection.close()

    with TestClient(create_app(path)) as client:
        response = client.post(
            "/api/example/rows",
            json={
                "start_row": 0,
                "end_row": 1,
                "sorts": [{"column": "name", "direction": "desc"}],
                "filters": {"name": {"kind": "text", "operator": "contains", "value": "A"}},
            },
        )
        assert response.status_code == 200
        assert [column["name"] for column in response.json()["columns"]] == ["id", "name"]
        assert response.json()["rows"] == [[3, "Charlie"]]
        assert [column["name"] for column in client.get("/api/example/schema").json()["columns"]] == ["id", "name"]
        assert client.get("/api/example/values", params={"column": "name"}).json() == {
            "kind": "values",
            "values": ["Alpha", "Bravo", "Charlie"],
        }


def test_schema_and_value_choices_read_the_fixture(client: TestClient) -> None:
    schema = client.get("/api/example/schema")
    assert schema.status_code == 200
    assert [(column["name"], column["data_type"]) for column in schema.json()["columns"]] == [
        ("id", "BIGINT"),
        ("status", "VARCHAR"),
        ("amount", "DECIMAL(10,2)"),
        ("created_at", "TIMESTAMP"),
        ("note", "VARCHAR"),
    ]

    status = client.get("/api/example/values", params={"column": "status"})
    assert status.status_code == 200
    assert status.json() == {"kind": "values", "values": ["active", "complete", "pending", None]}

    note = client.get("/api/example/values", params={"column": "note"})
    assert note.status_code == 200
    assert note.json() == {"kind": "too_many"}


def test_long_value_choice_falls_back_to_text_filter(tmp_path: Path) -> None:
    path = tmp_path / "long-value.parquet"
    writer = duckdb.connect(":memory:")
    try:
        writer.sql("SELECT 1 AS id, repeat('x', 257) AS label").write_parquet(str(path))
    finally:
        writer.close()

    with TestClient(create_app(path)) as client:
        assert client.get("/api/example/values", params={"column": "label"}).json() == {"kind": "too_long"}


def test_value_choices_reject_unknown_or_non_string_columns(client: TestClient) -> None:
    for column in ("", "missing", "amount"):
        response = client.get("/api/example/values", params={"column": column})
        assert response.status_code == 422


def test_sort_runs_before_slicing_and_keeps_nulls_last(client: TestClient) -> None:
    first = client.post(
        "/api/example/rows",
        json={"start_row": 0, "end_row": 1, "sorts": [{"column": "amount", "direction": "desc"}]},
    )
    assert first.status_code == 200
    assert first.json()["rows"][0][:3] == [400, "active", "2912.50"]

    status = client.post(
        "/api/example/rows",
        json={"start_row": 0, "end_row": 3, "sorts": [{"column": "status", "direction": "desc"}]},
    )
    assert status.status_code == 200
    assert [row[0] for row in status.json()["rows"]] == [2, 5, 8]

    null_last = client.post(
        "/api/example/rows",
        json={"start_row": 399, "end_row": 400, "sorts": [{"column": "status", "direction": "desc"}]},
    )
    assert null_last.status_code == 200
    assert null_last.json()["rows"][0][:2] == [391, None]

    multi_sort = client.post(
        "/api/example/rows",
        json={
            "start_row": 0,
            "end_row": 3,
            "sorts": [
                {"column": "status", "direction": "desc"},
                {"column": "amount", "direction": "desc"},
            ],
        },
    )
    assert multi_sort.status_code == 200
    assert [row[0] for row in multi_sort.json()["rows"]] == [398, 395, 392]


def test_invalid_sort_is_rejected_at_the_http_boundary(client: TestClient) -> None:
    for params in (
        {"sorts": [{"column": "amount; DROP TABLE data", "direction": "desc"}]},
        {"sorts": [{"column": "amount"}]},
        {"sorts": [{"column": "amount", "direction": "sideways"}]},
        {"sorts": [{"column": "amount", "direction": "asc"}, {"column": "amount", "direction": "desc"}]},
        {"sorts": [{"column": "amount", "direction": "asc"}] * 11},
    ):
        response = client.post("/api/example/rows", json={"start_row": 0, "end_row": 1, **params})
        assert response.status_code == 422
    assert client.post("/api/example/rows", json={"start_row": 0, "end_row": 1}).status_code == 200


@pytest.mark.parametrize(
    ("failure", "status_code"),
    [
        (WorkerOutputTooLargeError("too large"), 413),
        (WorkerTimeoutError("too slow"), 504),
        (WorkerProcessError("failed"), 503),
    ],
)
def test_row_worker_failures_are_mapped_to_http(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, failure: Exception, status_code: int
) -> None:
    async def fail(_self: DemoSessionManager, _request: RowRequest) -> RowBlock:
        raise failure

    monkeypatch.setattr(DemoSessionManager, "fetch_rows", fail)
    response = client.post("/api/example/rows", json={"start_row": 0, "end_row": 1})
    assert response.status_code == status_code


@pytest.mark.parametrize(
    ("failure", "status_code"),
    [
        (WorkerOutputTooLargeError("too large"), 413),
        (WorkerTimeoutError("too slow"), 504),
        (WorkerProcessError("failed"), 503),
    ],
)
def test_schema_worker_failures_are_mapped_to_http(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, failure: Exception, status_code: int
) -> None:
    async def fail(_self: DemoSessionManager) -> ResultSchema:
        raise failure

    monkeypatch.setattr(DemoSessionManager, "fetch_schema", fail)
    assert client.get("/api/example/schema").status_code == status_code


def test_value_picker_maps_worker_timeout_to_http(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(_self: DemoSessionManager, _column: str) -> ValueOptionsResult:
        raise WorkerTimeoutError("too slow")

    monkeypatch.setattr(DemoSessionManager, "fetch_values", fail)
    assert client.get("/api/example/values", params={"column": "status"}).status_code == 504


def test_text_filters_apply_before_sorting_and_paging(client: TestClient) -> None:
    only_last_order = client.post(
        "/api/example/rows",
        json={
            "start_row": 0,
            "end_row": 1,
            "filters": {"note": {"kind": "text", "operator": "contains", "value": "EXAMPLE ORDER 400"}},
        },
    )
    assert only_last_order.status_code == 200
    assert [row[0] for row in only_last_order.json()["rows"]] == [400]
    assert only_last_order.json()["end_of_result"] is True

    combined = client.post(
        "/api/example/rows",
        json={
            "start_row": 0,
            "end_row": 2,
            "filters": {
                "status": {"kind": "text", "operator": "equals", "value": "ACTIVE"},
                "note": {"kind": "text", "operator": "contains", "value": "corrected invoice"},
            },
        },
    )
    assert combined.status_code == 200
    assert [row[0] for row in combined.json()["rows"]] == [13, 52]


def test_value_filters_handle_null_and_empty_selections(client: TestClient) -> None:
    blanks = client.post(
        "/api/example/rows",
        json={"start_row": 0, "end_row": 2, "filters": {"status": {"kind": "values", "values": [None]}}},
    )
    assert blanks.status_code == 200
    assert [row[0] for row in blanks.json()["rows"]] == [17, 34]
    assert blanks.json()["end_of_result"] is False

    active_or_blank = client.post(
        "/api/example/rows",
        json={"start_row": 0, "end_row": 7, "filters": {"status": {"kind": "values", "values": ["active", None]}}},
    )
    assert active_or_blank.status_code == 200
    assert [row[0] for row in active_or_blank.json()["rows"]] == [1, 4, 7, 10, 13, 16, 17]

    none_selected = client.post(
        "/api/example/rows",
        json={"start_row": 0, "end_row": 1, "filters": {"status": {"kind": "values", "values": []}}},
    )
    assert none_selected.status_code == 200
    assert none_selected.json()["rows"] == []
    assert none_selected.json()["end_of_result"] is True


def test_invalid_filters_are_rejected_at_the_http_boundary(client: TestClient) -> None:
    for filters in (
        {"amount": {"kind": "text", "operator": "equals", "value": "12.50"}},
        {"status": {"kind": "text", "operator": "starts_with", "value": "act"}},
        {"status": {"kind": "text", "operator": "contains", "value": ""}},
        {"status": {"kind": "values", "values": ["active"] * 26}},
    ):
        response = client.post("/api/example/rows", json={"start_row": 0, "end_row": 1, "filters": filters})
        assert response.status_code == 422


def test_missing_fixture_reports_how_to_create_it(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path / "missing.parquet")) as client:
        response = client.post("/api/example/rows", json={"start_row": 0, "end_row": 1})
        assert response.status_code == 503
        assert "fixture-parquet" in response.json()["detail"]
        assert client.get("/api/example/schema").status_code == 503
        assert client.get("/api/example/values", params={"column": "status"}).status_code == 503


def test_row_block_keeps_duplicate_column_names_positionally() -> None:
    columns = (Column(name="value", data_type="BIGINT"), Column(name="value", data_type="BIGINT"))
    block = RowBlock(columns=columns, rows=((1, 2),), start_row=0, end_of_result=True)
    payload = block.model_dump(mode="json")
    assert [column["name"] for column in payload["columns"]] == ["value", "value"]
    assert payload["rows"] == [[1, 2]]

    try:
        RowBlock(columns=columns, rows=((1,),), start_row=0, end_of_result=True)
    except ValidationError:
        pass
    else:
        raise AssertionError("A row shorter than the ordered schema must be rejected")
