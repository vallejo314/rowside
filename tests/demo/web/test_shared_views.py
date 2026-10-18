from pathlib import Path

from fastapi.testclient import TestClient

from slack_parquet_viewer.demo.web.server import create_app


def test_demo_share_reopens_latest_settings_and_deleted_reply_keeps_source_after_restart(tmp_path: Path) -> None:
    source = tmp_path / "orders.csv"
    source.write_text("id,status\n" + "".join(f"{index},active\n" for index in range(1, 81)))
    directory = tmp_path / "state"
    with TestClient(create_app(source, state_directory=directory)) as client:
        state = client.get("/api/example/state").json()
        source_ref = {"file_id": state["scope"]["file_id"]}
        grid: dict[str, object] = {
            "sorts": [{"column": "id", "direction": "desc"}],
            "filters": {"status": {"kind": "values", "values": ["active"]}},
        }
        definition: dict[str, object] = {
            "source": source_ref,
            "sql": "SELECT * FROM data LIMIT 65",
            "grid": grid,
        }
        private = client.post("/api/example/views", json={"name": "Orders", "definition": definition}).json()
        request = {"private_view_id": private["id"], "expected_revision": 1, "name": "Orders", "operation_id": "a" * 32}
        response = client.post("/api/example/views/share", json=request)
        assert response.status_code == 200, response.text
        shared = response.json()
        assert client.post("/api/example/views/share", json=request).json() == shared
        replies = client.get("/api/example/shared-replies").json()
        assert len(replies) == 1
        assert shared["id"] in replies[0]["viewer_path"]
        assert "SELECT" not in str(replies[0]["metadata"])
        initial = client.get(f"/api/example/state?shared_view={shared['id']}").json()["initial_view"]
        applied = client.post("/api/example/query/apply", json=initial["view"]["definition"])
        assert applied.status_code == 200, applied.text
        result = applied.json()
        assert [row[0] for row in result["block"]["rows"]] == list(range(65, 15, -1))
        deleted = client.post(
            "/api/example/shared-views/delete", json={"view_id": shared["id"], "expected_revision": 1}
        )
        assert deleted.status_code == 200
        old = client.post(
            "/api/example/query/rows",
            json={"result_id": result["result_id"], "start_row": 0, "end_row": 1, **grid},
        )
        assert old.status_code == 200
        assert old.json()["rows"][0][0] == 65
    with TestClient(create_app(source, state_directory=directory)) as client:
        state = client.get(f"/api/example/state?shared_view={shared['id']}").json()
        assert state["initial_view"]["view"] is None
        assert state["initial_view"]["source"]["file_id"] == source_ref["file_id"]
        assert [view["id"] for view in state["views"]] == [private["id"]]
