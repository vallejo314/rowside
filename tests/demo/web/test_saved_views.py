import csv
import io
import json
from pathlib import Path

from fastapi.testclient import TestClient

from slack_parquet_viewer.demo.fixtures.workbook import write_example_workbook
from slack_parquet_viewer.demo.web.server import create_app


def test_saved_view_restart_preserves_sql_limit_and_filtered_table_json_export(tmp_path: Path) -> None:
    path = tmp_path / "orders.csv"
    path.write_text(
        "id,status\n" + "".join(f"{index},{'later' if index > 150 else 'early'}\n" for index in range(1, 201))
    )
    state_directory = tmp_path / "state"
    with TestClient(create_app(path, state_directory=state_directory)) as client:
        file_id = client.get("/api/example/state").json()["scope"]["file_id"]
        definition = {
            "version": 1,
            "source": {"file_id": file_id},
            "sql": "SELECT * FROM data LIMIT 180",
            "grid": {
                "sorts": [{"column": "id", "direction": "desc"}],
                "filters": {"status": {"kind": "values", "values": ["later"]}},
            },
        }
        saved = client.post("/api/example/views", json={"name": "Later Orders", "definition": definition})
        assert saved.status_code == 200
    with TestClient(create_app(path, state_directory=state_directory)) as client:
        restored = client.get("/api/example/state").json()["views"][0]["definition"]
        applied = client.post("/api/example/query/apply", json=restored)
        assert applied.status_code == 200, applied.text
        result = applied.json()
        expected_ids = list(range(180, 150, -1))
        assert [row[0] for row in result["block"]["rows"]] == expected_ids
        assert result["block"]["end_of_result"] is True
        request = {"result_id": result["result_id"], **restored["grid"]}
        rows = client.post("/api/example/query/rows", json={**request, "start_row": 0, "end_row": 50})
        assert rows.json() == result["block"]
        records = client.post("/api/example/query/json", json={**request, "start_row": 0, "end_row": 50})
        assert [json.loads(record)["id"] for record in records.json()["records"]] == expected_ids
        exported = client.post("/api/example/query/export/csv", json=request)
        download = client.get(exported.json()["download_path"])
        assert [int(row[0]) for row in list(csv.reader(io.StringIO(download.text)))[1:]] == expected_ids
        incompatible = {**restored, "grid": {"filters": {"missing": {"kind": "values", "values": ["x"]}}}}
        for _ in range(3):
            assert client.post("/api/example/query/apply", json=incompatible).status_code == 422
        assert (
            client.post("/api/example/query/rows", json={**request, "start_row": 0, "end_row": 50}).status_code == 200
        )
        assert client.post("/api/example/query/export/csv", json=request).status_code == 200


def test_workbook_view_recreates_handles_and_failed_apply_preserves_previous_selection(tmp_path: Path) -> None:
    path = write_example_workbook(tmp_path / "orders.xlsx")
    state_directory = tmp_path / "state"
    with TestClient(create_app(path, state_directory=state_directory)) as client:
        file_id = client.get("/api/example/state").json()["scope"]["file_id"]
        definition = {
            "source": {"file_id": file_id, "workbook": {"sheet_id": "1", "table_name": "OrdersData"}},
            "sql": "SELECT order_id, customer FROM data LIMIT 10",
            "grid": {
                "sorts": [{"column": "order_id", "direction": "desc"}],
                "filters": {"customer": {"kind": "values", "values": ["Customer 2"]}},
            },
        }
        saved = client.post("/api/example/views", json={"name": "Customer Orders", "definition": definition})
        assert saved.status_code == 200
        first = client.post("/api/example/query/apply", json=saved.json()["definition"])
        assert first.status_code == 200, first.text
        first_id = first.json()["dataset"]["dataset_id"]
    with TestClient(create_app(path, state_directory=state_directory)) as client:
        definition = client.get("/api/example/state").json()["views"][0]["definition"]
        applied = client.post("/api/example/query/apply", json=definition)
        assert applied.status_code == 200, applied.text
        assert applied.json()["dataset"]["dataset_id"] != first_id
        assert [row[0] for row in applied.json()["block"]["rows"]] == ["ORD-006", "ORD-001"]
        old_dataset = applied.json()["dataset"]["dataset_id"]
        for bottom in range(6, 17):
            failed = client.post(
                "/api/example/query/apply",
                json={
                    **definition,
                    "source": {
                        "file_id": file_id,
                        "workbook": {
                            "sheet_id": "1",
                            "rectangle": {"top": 4, "left": 2, "bottom": bottom, "right": 3},
                        },
                    },
                    "sql": "SELECT missing FROM data",
                },
            )
            assert failed.status_code == 422, failed.text
        bad = {**definition, "source": {"file_id": file_id, "workbook": {"sheet_id": "1", "table_name": "Rates"}}}
        assert client.post("/api/example/query/apply", json=bad).status_code == 422
        previous = client.post(
            "/api/example/query/run",
            json={"sql": definition["sql"], "dataset_id": old_dataset, "start_row": 0, "end_row": 50},
        )
        assert previous.status_code == 200, previous.text
        successful = client.post(
            "/api/example/query/apply",
            json={
                "source": {"file_id": file_id, "workbook": {"sheet_id": "1", "table_name": "Rates"}},
                "sql": "SELECT * FROM data",
            },
        )
        assert successful.status_code == 200, successful.text
