"""Exercise the example row API through HTTP and its response contract."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from slack_parquet_viewer.demo.fixture import write_example_parquet
from slack_parquet_viewer.domain.row_block import RowBlock, RowRange
from slack_parquet_viewer.domain.schema import Column
from slack_parquet_viewer.server import create_app


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    path = write_example_parquet(tmp_path / "example-orders.parquet")
    return TestClient(create_app(path))


def test_example_rows_are_sliced_with_ordered_schema_and_end_marker(client: TestClient) -> None:
    first = client.get("/api/example/rows", params={"start_row": 0, "end_row": 2})
    assert first.status_code == 200
    body = first.json()
    assert body["start_row"] == 0
    assert body["end_of_result"] is False
    assert [column["name"] for column in body["columns"]] == ["id", "status", "amount", "created_at", "note"]
    assert [row[0] for row in body["rows"]] == [1, 2]

    middle = client.get("/api/example/rows", params={"start_row": 50, "end_row": 100})
    assert middle.status_code == 200
    assert [row[0] for row in middle.json()["rows"]] == list(range(51, 101))
    assert middle.json()["end_of_result"] is False

    last = client.get("/api/example/rows", params={"start_row": 398, "end_row": 400})
    assert last.status_code == 200
    assert [row[0] for row in last.json()["rows"]] == [399, 400]
    assert last.json()["end_of_result"] is True

    beyond = client.get("/api/example/rows", params={"start_row": 400, "end_row": 402})
    assert beyond.status_code == 200
    assert beyond.json()["rows"] == []
    assert beyond.json()["end_of_result"] is True


def test_invalid_ranges_are_rejected_at_the_http_boundary(client: TestClient) -> None:
    for start_row, end_row in ((-1, 2), (1, 1), (2, 1), (0, 201)):
        response = client.get("/api/example/rows", params={"start_row": start_row, "end_row": end_row})
        assert response.status_code == 422


def test_row_range_can_have_no_user_sort() -> None:
    row_range = RowRange(start_row=0, end_row=1)
    assert row_range.sort_by is None
    assert row_range.sort_direction is None


def test_sort_runs_before_slicing_and_keeps_nulls_last(client: TestClient) -> None:
    first = client.get(
        "/api/example/rows",
        params={"start_row": 0, "end_row": 1, "sort_by": "amount", "sort_direction": "desc"},
    )
    assert first.status_code == 200
    assert first.json()["rows"][0][:3] == [400, "active", "2912.50"]

    status = client.get(
        "/api/example/rows",
        params={"start_row": 0, "end_row": 3, "sort_by": "status", "sort_direction": "desc"},
    )
    assert status.status_code == 200
    assert [row[0] for row in status.json()["rows"]] == [2, 5, 8]

    null_last = client.get(
        "/api/example/rows",
        params={"start_row": 399, "end_row": 400, "sort_by": "status", "sort_direction": "desc"},
    )
    assert null_last.status_code == 200
    assert null_last.json()["rows"][0][:2] == [391, None]


def test_invalid_sort_is_rejected_at_the_http_boundary(client: TestClient) -> None:
    for params in (
        {"sort_by": "amount; DROP TABLE data", "sort_direction": "desc"},
        {"sort_by": "amount"},
        {"sort_direction": "desc"},
        {"sort_by": "amount", "sort_direction": "sideways"},
    ):
        response = client.get("/api/example/rows", params={"start_row": 0, "end_row": 1, **params})
        assert response.status_code == 422


def test_missing_fixture_reports_how_to_create_it(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path / "missing.parquet"))
    response = client.get("/api/example/rows", params={"start_row": 0, "end_row": 1})
    assert response.status_code == 503
    assert "fixture-parquet" in response.json()["detail"]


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
