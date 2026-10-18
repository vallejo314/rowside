"""Exercise cached SQL results through the demo HTTP and worker path."""

from pathlib import Path
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from slack_parquet_viewer.demo.fixtures.orders import write_example_parquet
from slack_parquet_viewer.demo.web.server import create_app
from slack_parquet_viewer.demo.web.session_manager import DemoSessionManager
from slack_parquet_viewer.domain.query_errors import InvalidSqlError
from slack_parquet_viewer.domain.query_request import QueryRowRequest
from slack_parquet_viewer.domain.query_session import QueryRunResult, SnapshotValuesRequest
from slack_parquet_viewer.domain.string_filter import ValueOptionsResult
from slack_parquet_viewer.worker.errors import WorkerOutputTooLargeError, WorkerProcessError, WorkerTimeoutError


def test_sql_run_projects_filters_aggregates_and_pages(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        result = _run(client, "SELECT id, status FROM data WHERE status = 'active' ORDER BY id DESC", end=2)
        first = result["block"]
        second = _page(client, result["result_id"], 2, 4)
        assert [column["name"] for column in first["columns"]] == ["id", "status"]
        assert first["rows"] == [[400, "active"], [397, "active"]]
        assert second.json()["rows"] == [[394, "active"], [388, "active"]]
        assert first["end_of_result"] is False

        aggregate = _run(client, "SELECT status, count(*) AS n FROM data GROUP BY status ORDER BY status", end=10)
        assert [column["name"] for column in aggregate["block"]["columns"]] == ["status", "n"]
        assert len(aggregate["block"]["rows"]) == 4
        assert aggregate["block"]["end_of_result"] is True


def test_sql_run_rejects_mutations_and_recovers(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        for sql in (
            "DROP VIEW data",
            "SELECT 1; DROP VIEW data",
            "UPDATE data SET id = 1",
            "SELECT FROM",
            "SELECT id AS duplicate, amount AS duplicate FROM data",
        ):
            response = client.post("/api/example/query/run", json={"sql": sql, "start_row": 0, "end_row": 1})
            assert response.status_code == 422, sql
        okay = _run(client, "WITH selected AS (SELECT id FROM data) SELECT * FROM selected LIMIT 1", end=1)
        assert okay["block"]["rows"] == [[1]]


def test_sql_page_rejects_invalid_grid_requests(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        result_id = _run(client, "SELECT id, status, amount FROM data", end=1)["result_id"]
        base = {"result_id": result_id, "start_row": 0, "end_row": 1}
        bad_changes = (
            {"start_row": -1},
            {"end_row": 0},
            {"end_row": 201},
            {"sorts": [{"column": "id"}]},
            {"sorts": [{"column": "id", "direction": "sideways"}]},
            {"sorts": [{"column": "id", "direction": "asc"}] * 11},
            {"filters": {"status": {"kind": "text", "operator": "starts_with", "value": "act"}}},
            {"filters": {"status": {"kind": "text", "operator": "contains", "value": ""}}},
            {"filters": {"status": {"kind": "values", "values": ["active"] * 26}}},
            {"filters": {"amount": {"kind": "text", "operator": "equals", "value": "12.50"}}},
        )
        for changes in bad_changes:
            response = client.post("/api/example/query/rows", json={**base, **changes})
            assert response.status_code == 422, changes
        assert client.post("/api/example/query/rows", json=base).status_code == 200


@pytest.mark.parametrize(
    ("failure", "status_code"),
    [
        (InvalidSqlError("bad SQL"), 422),
        (WorkerOutputTooLargeError("too large"), 413),
        (WorkerTimeoutError("too slow"), 504),
        (WorkerProcessError("failed"), 503),
    ],
)
def test_run_worker_failures_are_mapped_to_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception, status_code: int
) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")

    async def fail(_self: DemoSessionManager, _request: QueryRowRequest) -> QueryRunResult:
        raise failure

    monkeypatch.setattr(DemoSessionManager, "run_query", fail)
    with TestClient(create_app(path)) as client:
        response = client.post(
            "/api/example/query/run", json={"sql": "SELECT * FROM data", "start_row": 0, "end_row": 1}
        )
        assert response.status_code == status_code


def test_grid_sort_preserves_limited_membership_and_stable_pages(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        result_id = _run(client, "SELECT id FROM data ORDER BY id LIMIT 100", end=2)["result_id"]
        reversed_page = _page(client, result_id, 0, 2, sorts=[{"column": "id", "direction": "desc"}])
        assert reversed_page.json()["rows"] == [[100], [99]]

        limited = _run(client, "SELECT id, status FROM data WHERE status = 'active' ORDER BY id DESC LIMIT 4", end=2)
        sorts = [{"column": "status", "direction": "asc"}]
        first = _page(client, limited["result_id"], 0, 2, sorts=sorts)
        second = _page(client, limited["result_id"], 2, 4, sorts=sorts)
        assert [row[0] for row in first.json()["rows"]] == [400, 397]
        assert [row[0] for row in second.json()["rows"]] == [394, 388]
        assert second.json()["end_of_result"] is True


def test_grid_filter_applies_after_query_limit_and_before_paging(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        result_id = _run(client, "SELECT id, status FROM data ORDER BY id LIMIT 10", end=2)["result_id"]
        state = {
            "filters": {"status": {"kind": "values", "values": ["active"]}},
            "sorts": [{"column": "id", "direction": "desc"}],
        }
        first = _page(client, result_id, 0, 2, **state)
        second = _page(client, result_id, 2, 4, **state)
        assert [row[0] for row in first.json()["rows"]] == [10, 7]
        assert [row[0] for row in second.json()["rows"]] == [4, 1]
        assert second.json()["end_of_result"] is True


def test_grid_filter_uses_output_names_and_bound_values(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        result_id = _run(client, 'SELECT id, status AS "State Label" FROM data WHERE id BETWEEN 16 AND 18 ORDER BY id')[
            "result_id"
        ]
        text = _page(
            client,
            result_id,
            0,
            2,
            filters={"State Label": {"kind": "text", "operator": "contains", "value": "ACT"}},
        )
        null_choice = _page(client, result_id, 0, 2, filters={"State Label": {"kind": "values", "values": [None]}})
        invalid = _page(
            client,
            result_id,
            0,
            2,
            filters={"id": {"kind": "text", "operator": "equals", "value": "16"}},
        )
        none_selected = _page(client, result_id, 0, 2, filters={"State Label": {"kind": "values", "values": []}})
        assert text.json()["rows"] == [[16, "active"]]
        assert null_choice.json()["rows"] == [[17, None]]
        assert none_selected.json()["rows"] == []
        assert none_selected.json()["end_of_result"] is True
        assert invalid.status_code == 422

        note_id = _run(client, "SELECT id, note FROM data ORDER BY id LIMIT 10")["result_id"]
        injection = _page(
            client,
            note_id,
            0,
            2,
            filters={"note": {"kind": "text", "operator": "contains", "value": "' OR TRUE --"}},
        )
        assert injection.json()["rows"] == []


def test_value_choices_use_the_stored_limited_result(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        result_id = _run(client, 'SELECT status AS "State Label" FROM data ORDER BY id LIMIT 4')["result_id"]
        choices = _values(client, result_id, "State Label")
        assert choices.json() == {"kind": "values", "values": ["active", "complete", "pending"]}

        null_id = _run(client, "SELECT status FROM data WHERE id BETWEEN 16 AND 18")["result_id"]
        assert _values(client, null_id, "status").json() == {
            "kind": "values",
            "values": ["active", "complete", None],
        }
        many_id = _run(client, "SELECT id::VARCHAR AS label FROM data WHERE id <= 26")["result_id"]
        assert _values(client, many_id, "label").json() == {"kind": "too_many"}
        long_id = _run(client, "SELECT repeat('x', 257) AS label")["result_id"]
        assert _values(client, long_id, "label").json() == {"kind": "too_long"}
        number_id = _run(client, "SELECT id FROM data LIMIT 1")["result_id"]
        assert _values(client, number_id, "id").status_code == 422


def test_volatile_sql_pages_do_not_overlap(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        run = _run(client, "SELECT id FROM data ORDER BY random()")
        first = run["block"]["rows"]
        second = _page(client, run["result_id"], 50, 100).json()["rows"]
        again = _page(client, run["result_id"], 0, 50).json()["rows"]
        assert first == again
        assert len({row[0] for row in first + second}) == 100


def test_evicted_result_returns_gone(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        old_id = _run(client, "SELECT id FROM data")["result_id"]
        _run(client, "SELECT status FROM data")
        _run(client, "SELECT amount FROM data")
        gone = _page(client, old_id, 0, 1)
        assert gone.status_code == 410
        assert "run the query again" in gone.json()["detail"]
        assert _values(client, old_id, "id").status_code == 410


def test_large_result_is_rejected_without_killing_worker(tmp_path: Path) -> None:
    path = tmp_path / "large.parquet"
    writer = duckdb.connect(":memory:")
    try:
        writer.sql("SELECT range AS id FROM range(100001)").write_parquet(str(path))
    finally:
        writer.close()

    with TestClient(create_app(path)) as client:
        response = client.post(
            "/api/example/query/run", json={"sql": "SELECT id FROM data", "start_row": 0, "end_row": 50}
        )
        assert response.status_code == 413
        assert "100,000 rows" in response.json()["detail"]
        assert _run(client, "SELECT id FROM data LIMIT 1", end=1)["block"]["rows"] == [[0]]


def test_value_choices_map_worker_timeout_to_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")

    async def fail(_self: DemoSessionManager, _request: SnapshotValuesRequest) -> ValueOptionsResult:
        raise WorkerTimeoutError("too slow")

    monkeypatch.setattr(DemoSessionManager, "fetch_query_values", fail)
    with TestClient(create_app(path)) as client:
        assert _values(client, "0" * 32, "status").status_code == 504


def _run(client: TestClient, sql: str, *, end: int = 50) -> dict[str, Any]:
    response = client.post("/api/example/query/run", json={"sql": sql, "start_row": 0, "end_row": end})
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


def _page(client: TestClient, result_id: str, start: int, end: int, **state: Any) -> Response:
    return client.post(
        "/api/example/query/rows", json={"result_id": result_id, "start_row": start, "end_row": end, **state}
    )


def _values(client: TestClient, result_id: str, column: str) -> Response:
    return client.post("/api/example/query/values", json={"result_id": result_id, "column": column})
