"""Check ticket validation, iframe policy, and opaque-origin asset access."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.viewer_scope import ViewerScope
from rowside.hosted.embed import create_embed_assets_app, create_embed_router


def test_public_landing_page_disallows_connections_and_framing(client: TestClient) -> None:
    landing = client.get("/reader")
    assert landing.status_code == 200
    assert landing.headers["cache-control"] == "no-store"
    assert "connect-src 'none'" in landing.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in landing.headers["content-security-policy"]


def test_embed_requires_a_live_ticket_and_sets_slack_frame_policy(client: TestClient, sessions: ViewerSessions) -> None:
    scope = ViewerScope(team_id="T123", user_id="U123", file_id="F123")
    ticket = sessions.issue_launch(scope)
    page = client.get("/embed/viewer", params={"ticket": ticket})
    assert page.status_code == 200
    assert page.text == "<html>viewer</html>"
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["referrer-policy"] == "no-referrer"
    ancestors = next(
        directive.strip().split()
        for directive in page.headers["content-security-policy"].split(";")
        if directive.strip().startswith("frame-ancestors ")
    )
    assert ancestors == [
        "frame-ancestors",
        "https://*.slack.com",
        "https://*.slack-gov.com",
        "https://*.slack-mcps.com",
        "https://slack-mcps-host.com",
    ]
    sessions.exchange(ticket)
    reused = client.get("/embed/viewer", params={"ticket": ticket})
    assert reused.status_code == 403


def test_assets_allow_only_the_opaque_origin_in_cors(client: TestClient) -> None:
    asset = client.get("/assets/viewer.js", headers={"Origin": "null"})
    other_origin = client.get("/assets/viewer.js", headers={"Origin": "https://evil.example"})
    assert asset.status_code == 200
    assert asset.headers["access-control-allow-origin"] == "null"
    assert "access-control-allow-origin" not in other_origin.headers


@pytest.fixture
def sessions() -> ViewerSessions:
    return ViewerSessions(b"v" * 32)


@pytest.fixture
def client(tmp_path: Path, sessions: ViewerSessions) -> Iterator[TestClient]:
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<html>viewer</html>", encoding="utf-8")
    (assets / "viewer.js").write_text("export const viewer = true;", encoding="utf-8")
    app = FastAPI()
    app.include_router(create_embed_router(sessions, dist, "https://viewer.example.com"))
    app.mount("/assets", create_embed_assets_app(dist))
    with TestClient(app, base_url="https://viewer.example.com") as http:
        yield http
