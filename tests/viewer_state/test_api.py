from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header
from fastapi.testclient import TestClient

from rowside.auth.api import viewer_scope_from_authorization
from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.api import create_state_router
from rowside.viewer_state.store import ViewerStateStore


def test_state_routes_derive_ownership_from_live_bearer_credentials(tmp_path: Path) -> None:
    sessions = ViewerSessions(b"s" * 32)
    store = ViewerStateStore(tmp_path)

    def scope_for_request(authorization: str | None = Header(default=None)) -> ViewerScope:
        return viewer_scope_from_authorization(authorization, sessions)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        await store.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(create_state_router(store, scope_for_request))
    scope = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
    first = sessions.exchange(sessions.issue_launch(scope))
    second = sessions.exchange(sessions.issue_launch(scope.model_copy(update={"user_id": "U2"})))
    headers = {"Authorization": f"Bearer {first.token}"}
    with TestClient(app) as client:
        assert client.get("/state").status_code == 401
        state = client.get("/state", headers=headers)
        assert state.json()["scope"] == scope.model_dump()
        assert state.headers["cache-control"] == "no-store"
        payload = {"name": "Saved", "definition": {"source": {"file_id": "F1"}, "sql": "SELECT 1"}}
        saved = client.post("/views", headers=headers, json=payload)
        assert saved.status_code == 200
        assert saved.json()["kind"] == "private"
        assert saved.json()["definition"]["source"] == {"kind": "file", "file_id": "F1", "workbook": None}
        assert len(client.get("/state", headers=headers).json()["views"]) == 1
        assert client.get("/state", headers={"Authorization": f"Bearer {second.token}"}).json()["views"] == []
        assert client.post("/views", headers=headers, json={**payload, "user_id": "U2"}).status_code == 422
        assert client.post("/views", headers=headers, json={**payload, "kind": "shared"}).status_code == 422
        wrong_source = {"name": "Wrong", "definition": {"source": {"file_id": "F2"}, "sql": "SELECT 1"}}
        assert client.post("/views", headers=headers, json=wrong_source).status_code == 422
        delete_request = {"view_id": saved.json()["id"], "expected_revision": 1}
        assert client.post("/views/delete", json=delete_request).status_code == 401
        assert (
            client.post(
                "/views/delete", headers={"Authorization": f"Bearer {second.token}"}, json=delete_request
            ).status_code
            == 404
        )
        assert (
            client.post("/views/delete", headers=headers, json={**delete_request, "expected_revision": 2}).status_code
            == 409
        )
        assert (
            client.post("/views/delete", headers=headers, json={**delete_request, "expected_revision": 0}).status_code
            == 422
        )
        assert (
            client.post("/views/delete", headers=headers, json={**delete_request, "user_id": "U2"}).status_code == 422
        )
        deleted = client.post("/views/delete", headers=headers, json=delete_request)
        assert deleted.status_code == 200
        assert deleted.json() == {"id": saved.json()["id"]}
        assert deleted.headers["cache-control"] == "no-store"
        assert client.get("/state", headers=headers).json()["views"] == []
        assert client.post("/views/delete", headers=headers, json=delete_request).status_code == 404
        assert (
            client.post("/preferences", headers=headers, json={"theme": "light", "expected_revision": 0}).status_code
            == 200
        )
        assert (
            client.post("/preferences", headers=headers, json={"theme": "dark", "expected_revision": 0}).status_code
            == 409
        )
        sessions.revoke(first.token)
        assert client.get("/state", headers=headers).status_code == 401
