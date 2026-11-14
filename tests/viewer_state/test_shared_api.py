from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.testclient import TestClient

from rowside.auth.api import viewer_identity_from_authorization
from rowside.auth.viewer_sessions import ViewerSessions
from rowside.demo.web.shared_views import DemoViewPublisher
from rowside.domain.viewer_launch import SlackThread, ViewerLaunchContext
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.api import create_state_router
from rowside.viewer_state.publishing import ViewSharing
from rowside.viewer_state.store import ViewerStateStore


def test_share_update_copy_and_deleted_launch_keep_file_and_user_boundaries(tmp_path: Path) -> None:
    sessions = ViewerSessions(b"s" * 32)
    store = ViewerStateStore(tmp_path)
    publisher = DemoViewPublisher()
    first = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
    context = ViewerLaunchContext(thread=SlackThread(channel_id="C1", thread_ts="123.456"))
    headers = []
    for user in ("U1", "U2", "U3"):
        token = sessions.exchange(sessions.issue_launch(first.model_copy(update={"user_id": user}), context)).token
        headers.append({"Authorization": f"Bearer {token}"})

    def scope_for_request(authorization: str | None = Header(default=None)) -> ViewerScope:
        identity = viewer_identity_from_authorization(authorization, sessions)
        if identity.scope.user_id == "U3":
            raise HTTPException(status_code=403, detail="Source access denied")
        return identity.scope

    def launch(request: Request) -> ViewerLaunchContext:
        return viewer_identity_from_authorization(request.headers.get("authorization"), sessions).launch

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        await store.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(
        create_state_router(store, scope_for_request, sharing=ViewSharing(store, publisher), launch_context_for=launch)
    )
    definition = {"source": {"file_id": "F1"}, "sql": "SELECT 1"}
    with TestClient(app) as client:
        private = client.post("/views", headers=headers[0], json={"name": "Orders", "definition": definition}).json()
        other = client.post("/views", headers=headers[1], json={"name": "orders", "definition": definition}).json()
        request = {"private_view_id": private["id"], "expected_revision": 1, "name": "Orders", "operation_id": "a" * 32}
        assert client.post("/views/share", json=request).status_code == 401
        assert (
            client.post("/views/share", headers=headers[0], json={**request, "channel_id": "FORGED"}).status_code == 422
        )
        response = client.post("/views/share", headers=headers[0], json=request)
        assert response.status_code == 200, response.text
        shared = response.json()
        assert shared["kind"] == "shared"
        assert shared["id"] != private["id"]
        assert client.post("/views/share", headers=headers[0], json=request).json() == shared
        assert len(publisher.list_replies()) == 1
        reply = publisher.list_replies()[0]
        assert reply.viewer_path == f"/?shared_view={shared['id']}"
        assert reply.thread_ts == "123.456"
        second_views = client.get("/state", headers=headers[1]).json()["views"]
        assert {view["id"] for view in second_views} == {other["id"], shared["id"]}
        assert client.get("/state", headers=headers[2]).status_code == 403
        changed = client.post(
            "/shared-views/update",
            headers=headers[1],
            json={
                "view_id": shared["id"],
                "expected_revision": 1,
                "name": "Orders",
                "definition": {**definition, "sql": "SELECT 2"},
            },
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["revision"] == 2
        assert len(publisher.list_replies()) == 1
        copied = client.post(
            "/shared-views/copy-private",
            headers=headers[1],
            json={"shared_view_id": shared["id"], "expected_revision": 2},
        )
        assert copied.status_code == 200
        assert copied.json()["id"] == other["id"]
        assert copied.json()["definition"]["sql"] == "SELECT 2"
        assert (
            client.post(
                "/shared-views/delete", headers=headers[1], json={"view_id": shared["id"], "expected_revision": 2}
            ).status_code
            == 200
        )
        reopened = sessions.exchange(
            sessions.issue_launch(first, context.model_copy(update={"shared_view_id": shared["id"]}))
        )
        state = client.get("/state", headers={"Authorization": f"Bearer {reopened.token}"}).json()
        assert state["initial_view"]["view"] is None
        assert state["initial_view"]["source"]["file_id"] == "F1"
        assert all(view["kind"] == "private" for view in state["views"])
        assert (
            client.post(
                "/shared-views/copy-private",
                headers=headers[0],
                json={"shared_view_id": shared["id"], "expected_revision": 2},
            ).status_code
            == 410
        )
        assert len(publisher.list_replies()) == 1
