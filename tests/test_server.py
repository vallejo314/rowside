"""Exercise the example row API through HTTP and its response contract."""

from fastapi.testclient import TestClient
from pydantic import ValidationError

from slack_parquet_viewer.domain.row_block import RowBlock, RowRange
from slack_parquet_viewer.domain.schema import Column
from slack_parquet_viewer.server import app

client = TestClient(app)


def test_example_rows_are_sliced_with_ordered_schema_and_end_marker() -> None:
    first = client.get("/api/example/rows", params={"start_row": 0, "end_row": 2})
    assert first.status_code == 200
    body = first.json()
    assert body["start_row"] == 0
    assert body["end_of_result"] is False
    assert [column["name"] for column in body["columns"]] == ["id", "status", "amount", "created_at", "note"]
    assert [row[0] for row in body["rows"]] == [1, 2]

    last = client.get("/api/example/rows", params={"start_row": 2, "end_row": 4})
    assert last.status_code == 200
    assert last.json()["rows"][0][0] == 3
    assert last.json()["end_of_result"] is True

    beyond = client.get("/api/example/rows", params={"start_row": 4, "end_row": 6})
    assert beyond.status_code == 200
    assert beyond.json()["rows"] == []
    assert beyond.json()["end_of_result"] is True


def test_invalid_ranges_are_rejected_at_the_http_boundary() -> None:
    for start_row, end_row in ((-1, 2), (1, 1), (2, 1), (0, 201)):
        response = client.get("/api/example/rows", params={"start_row": start_row, "end_row": end_row})
        assert response.status_code == 422


def test_row_range_can_have_no_user_sort() -> None:
    row_range = RowRange(start_row=0, end_row=1)
    assert row_range.sort_by is None
    assert row_range.sort_direction is None


def test_sort_runs_before_slicing_and_keeps_nulls_last() -> None:
    first = client.get(
        "/api/example/rows",
        params={"start_row": 0, "end_row": 1, "sort_by": "amount", "sort_direction": "desc"},
    )
    assert first.status_code == 200
    assert first.json()["rows"][0][:3] == [2, "pending", "30.00"]

    status = client.get(
        "/api/example/rows",
        params={"start_row": 0, "end_row": 3, "sort_by": "status", "sort_direction": "desc"},
    )
    assert status.status_code == 200
    assert [row[0] for row in status.json()["rows"]] == [2, 1, 3]


def test_invalid_sort_is_rejected_at_the_http_boundary() -> None:
    for params in (
        {"sort_by": "amount; DROP TABLE data", "sort_direction": "desc"},
        {"sort_by": "amount"},
        {"sort_direction": "desc"},
        {"sort_by": "amount", "sort_direction": "sideways"},
    ):
        response = client.get("/api/example/rows", params={"start_row": 0, "end_row": 1, **params})
        assert response.status_code == 422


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
