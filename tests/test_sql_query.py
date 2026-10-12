"""Exercise bounded SQL previews through the demo HTTP and worker path."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from slack_parquet_viewer.data.duckdb_connection import open_restricted_parquet_connection
from slack_parquet_viewer.data.sql_query import InvalidSqlError, fetch_sql_values
from slack_parquet_viewer.demo.fixture import write_example_parquet
from slack_parquet_viewer.demo.server import create_app
from slack_parquet_viewer.demo.session_manager import DemoSessionManager
from slack_parquet_viewer.domain.query_request import QueryRowRequest, QueryValuesRequest
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.string_filter import TooManyValues, ValueChoices, ValueOptionsResult, ValuesTooLong
from slack_parquet_viewer.worker.session import WorkerOutputTooLargeError, WorkerProcessError, WorkerTimeoutError


def test_sql_query_projects_filters_aggregates_and_pages(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        sql = "SELECT id, status FROM data WHERE status = 'active' ORDER BY id DESC"
        first = client.post("/api/example/query/rows", json={"sql": sql, "start_row": 0, "end_row": 2})
        second = client.post("/api/example/query/rows", json={"sql": sql, "start_row": 2, "end_row": 4})
        assert first.status_code == second.status_code == 200
        assert [column["name"] for column in first.json()["columns"]] == ["id", "status"]
        assert first.json()["rows"] == [[400, "active"], [397, "active"]]
        assert second.json()["rows"] == [[394, "active"], [388, "active"]]
        assert first.json()["end_of_result"] is False

        aggregate = client.post(
            "/api/example/query/rows",
            json={
                "sql": "SELECT status, count(*) AS n FROM data GROUP BY status ORDER BY status",
                "start_row": 0,
                "end_row": 10,
            },
        )
        assert aggregate.status_code == 200
        assert [column["name"] for column in aggregate.json()["columns"]] == ["status", "n"]
        assert len(aggregate.json()["rows"]) == 4
        assert aggregate.json()["end_of_result"] is True


def test_sql_query_rejects_mutations_and_recovers(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        for sql in (
            "DROP VIEW data",
            "SELECT 1; DROP VIEW data",
            "UPDATE data SET id = 1",
            "SELECT FROM",
            "SELECT id AS duplicate, amount AS duplicate FROM data",
        ):
            response = client.post("/api/example/query/rows", json={"sql": sql, "start_row": 0, "end_row": 1})
            assert response.status_code == 422
        okay = client.post(
            "/api/example/query/rows",
            json={
                "sql": "WITH selected AS (SELECT id FROM data) SELECT * FROM selected LIMIT 1",
                "start_row": 0,
                "end_row": 1,
            },
        )
        assert okay.status_code == 200
        assert okay.json()["rows"] == [[1]]


def test_sql_query_rejects_invalid_grid_requests(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    base = {"sql": "SELECT id, status, amount FROM data", "start_row": 0, "end_row": 1}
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
    with TestClient(create_app(path)) as client:
        for changes in bad_changes:
            response = client.post("/api/example/query/rows", json={**base, **changes})
            assert response.status_code == 422, changes
        assert client.post("/api/example/query/rows", json=base).status_code == 200


@pytest.mark.parametrize(
    ("failure", "status_code"),
    [
        (WorkerOutputTooLargeError("too large"), 413),
        (WorkerTimeoutError("too slow"), 504),
        (WorkerProcessError("failed"), 503),
    ],
)
def test_sql_worker_failures_are_mapped_to_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception, status_code: int
) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")

    async def fail(_self: DemoSessionManager, _request: QueryRowRequest) -> RowBlock:
        raise failure

    monkeypatch.setattr(DemoSessionManager, "fetch_query_rows", fail)
    with TestClient(create_app(path)) as client:
        response = client.post(
            "/api/example/query/rows", json={"sql": "SELECT * FROM data", "start_row": 0, "end_row": 1}
        )
        assert response.status_code == status_code


def test_sql_grid_sort_preserves_limited_query_membership_and_stable_pages(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        reversed_page = client.post(
            "/api/example/query/rows",
            json={
                "sql": "SELECT id FROM data ORDER BY id LIMIT 100",
                "sorts": [{"column": "id", "direction": "desc"}],
                "start_row": 0,
                "end_row": 2,
            },
        )
        assert reversed_page.status_code == 200
        assert reversed_page.json()["rows"] == [[100], [99]]

        request = {
            "sql": "SELECT id, status FROM data WHERE status = 'active' ORDER BY id DESC LIMIT 4",
            "sorts": [{"column": "status", "direction": "asc"}],
        }
        first = client.post("/api/example/query/rows", json={**request, "start_row": 0, "end_row": 2})
        second = client.post("/api/example/query/rows", json={**request, "start_row": 2, "end_row": 4})
        assert first.status_code == second.status_code == 200
        assert [row[0] for row in first.json()["rows"]] == [388, 394]
        assert [row[0] for row in second.json()["rows"]] == [397, 400]
        assert second.json()["end_of_result"] is True


def test_sql_grid_sort_rejects_unknown_and_repeated_columns(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        request = {"sql": "SELECT id FROM data", "start_row": 0, "end_row": 1}
        unknown = client.post(
            "/api/example/query/rows", json={**request, "sorts": [{"column": "missing", "direction": "asc"}]}
        )
        repeated = client.post(
            "/api/example/query/rows",
            json={**request, "sorts": [{"column": "id", "direction": "asc"}, {"column": "id", "direction": "desc"}]},
        )
        assert unknown.status_code == repeated.status_code == 422


def test_sql_grid_filter_applies_after_query_limit_and_before_paging(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        request = {
            "sql": "SELECT id, status FROM data ORDER BY id LIMIT 10",
            "filters": {"status": {"kind": "values", "values": ["active"]}},
            "sorts": [{"column": "id", "direction": "desc"}],
        }
        first = client.post("/api/example/query/rows", json={**request, "start_row": 0, "end_row": 2})
        second = client.post("/api/example/query/rows", json={**request, "start_row": 2, "end_row": 4})
        assert first.status_code == second.status_code == 200
        assert [row[0] for row in first.json()["rows"]] == [10, 7]
        assert [row[0] for row in second.json()["rows"]] == [4, 1]
        assert second.json()["end_of_result"] is True


def test_sql_grid_filter_uses_output_names_and_bound_values(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        request = {"sql": 'SELECT id, status AS "State Label" FROM data WHERE id BETWEEN 16 AND 18 ORDER BY id'}
        text = client.post(
            "/api/example/query/rows",
            json={
                **request,
                "start_row": 0,
                "end_row": 2,
                "filters": {"State Label": {"kind": "text", "operator": "contains", "value": "ACT"}},
            },
        )
        null_choice = client.post(
            "/api/example/query/rows",
            json={
                **request,
                "start_row": 0,
                "end_row": 2,
                "filters": {"State Label": {"kind": "values", "values": [None]}},
            },
        )
        injection = client.post(
            "/api/example/query/rows",
            json={
                "sql": "SELECT id, note FROM data ORDER BY id LIMIT 10",
                "start_row": 0,
                "end_row": 2,
                "filters": {"note": {"kind": "text", "operator": "contains", "value": "' OR TRUE --"}},
            },
        )
        invalid = client.post(
            "/api/example/query/rows",
            json={
                **request,
                "start_row": 0,
                "end_row": 2,
                "filters": {"id": {"kind": "text", "operator": "equals", "value": "16"}},
            },
        )
        none_selected = client.post(
            "/api/example/query/rows",
            json={
                **request,
                "start_row": 0,
                "end_row": 2,
                "filters": {"State Label": {"kind": "values", "values": []}},
            },
        )
        assert text.status_code == null_choice.status_code == injection.status_code == none_selected.status_code == 200
        assert text.json()["rows"] == [[16, "active"]]
        assert null_choice.json()["rows"] == [[17, None]]
        assert injection.json()["rows"] == []
        assert none_selected.json()["rows"] == []
        assert none_selected.json()["end_of_result"] is True
        assert invalid.status_code == 422


def test_sql_value_choices_come_from_the_limited_query_result(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    connection = open_restricted_parquet_connection(path)
    try:
        choices = fetch_sql_values(
            QueryValuesRequest(
                sql='SELECT status AS "State Label" FROM data ORDER BY id LIMIT 4', column="State Label"
            ),
            path,
            connection=connection,
        )
        null_choice = fetch_sql_values(
            QueryValuesRequest(sql="SELECT status FROM data WHERE id BETWEEN 16 AND 18", column="status"),
            path,
            connection=connection,
        )
        assert choices == ValueChoices(values=("active", "complete", "pending"))
        assert null_choice == ValueChoices(values=("active", "complete", None))
    finally:
        connection.close()


def test_sql_value_choices_fall_back_and_validate_the_result_column(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    connection = open_restricted_parquet_connection(path)
    try:
        too_many = fetch_sql_values(
            QueryValuesRequest(sql="SELECT id::VARCHAR AS label FROM data WHERE id <= 26", column="label"),
            path,
            connection=connection,
        )
        too_long = fetch_sql_values(
            QueryValuesRequest(sql="SELECT repeat('x', 257) AS label", column="label"),
            path,
            connection=connection,
        )
        assert too_many == TooManyValues()
        assert too_long == ValuesTooLong()
        with pytest.raises(InvalidSqlError, match="non-string"):
            fetch_sql_values(QueryValuesRequest(sql="SELECT id FROM data", column="id"), path, connection=connection)
        with pytest.raises(InvalidSqlError, match="one SELECT"):
            fetch_sql_values(QueryValuesRequest(sql="DROP VIEW data", column="label"), path, connection=connection)
        with pytest.raises(InvalidSqlError, match="unique names"):
            fetch_sql_values(
                QueryValuesRequest(sql="SELECT status AS label, note AS label FROM data", column="label"),
                path,
                connection=connection,
            )
    finally:
        connection.close()


def test_sql_value_choices_are_served_through_the_worker_api(tmp_path: Path) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")
    with TestClient(create_app(path)) as client:
        choices = client.post(
            "/api/example/query/values",
            json={"sql": 'SELECT status AS "State Label" FROM data ORDER BY id LIMIT 4', "column": "State Label"},
        )
        too_many = client.post(
            "/api/example/query/values",
            json={"sql": "SELECT id::VARCHAR AS label FROM data WHERE id <= 26", "column": "label"},
        )
        invalid = client.post(
            "/api/example/query/values",
            json={"sql": "SELECT id FROM data", "column": "id"},
        )
        assert choices.status_code == too_many.status_code == 200
        assert choices.json() == {"kind": "values", "values": ["active", "complete", "pending"]}
        assert too_many.json() == {"kind": "too_many"}
        assert invalid.status_code == 422


def test_sql_value_choices_map_worker_timeout_to_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_example_parquet(tmp_path / "orders.parquet")

    async def fail(_self: DemoSessionManager, _request: QueryValuesRequest) -> ValueOptionsResult:
        raise WorkerTimeoutError("too slow")

    monkeypatch.setattr(DemoSessionManager, "fetch_query_values", fail)
    with TestClient(create_app(path)) as client:
        response = client.post("/api/example/query/values", json={"sql": "SELECT status FROM data", "column": "status"})
        assert response.status_code == 504
