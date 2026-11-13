"""Check ticket validation, iframe policy, and opaque-origin asset access."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.viewer_scope import ViewerScope
from rowside.hosted.embed import create_embed_assets_app, create_embed_router


def test_embed_requires_a_live_ticket_and_sets_slack_frame_policy(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<html>viewer</html>", encoding="utf-8")
    (assets / "viewer.js").write_text("export const viewer = true;", encoding="utf-8")
    sessions = ViewerSessions(b"v" * 32)
    scope = ViewerScope(team_id="T123", user_id="U123", file_id="F123")
    ticket = sessions.issue_launch(scope)
    app = FastAPI()
    app.include_router(create_embed_router(sessions, dist, "https://viewer.example.com"))
    app.mount("/assets", create_embed_assets_app(dist))

    with TestClient(app, base_url="https://viewer.example.com") as client:
        landing = client.get("/reader")
        page = client.get("/embed/viewer", params={"ticket": ticket})
        asset = client.get("/assets/viewer.js", headers={"Origin": "null"})
        other_origin = client.get("/assets/viewer.js", headers={"Origin": "https://evil.example"})
        sessions.exchange(ticket)
        reused = client.get("/embed/viewer", params={"ticket": ticket})

    assert landing.status_code == 200
    assert landing.headers["cache-control"] == "no-store"
    assert "connect-src 'none'" in landing.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in landing.headers["content-security-policy"]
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
    assert asset.status_code == 200
    assert asset.headers["access-control-allow-origin"] == "null"
    assert "access-control-allow-origin" not in other_origin.headers
    assert reused.status_code == 403
