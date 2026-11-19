"""Check fixed-expiry browser recovery without relaxing one-time launches."""

from collections.abc import Iterator
from email.utils import parsedate_to_datetime
from time import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from rowside.auth.api import create_viewer_auth_router
from rowside.auth.models import ViewerSessionCredentials
from rowside.auth.viewer_sessions import ViewerSessions, launch_reference
from rowside.domain.viewer_scope import ViewerScope

_ORIGIN = "https://viewer.example.com"
_COOKIE = "__Secure-rowside-session"
_SCOPE = ViewerScope(team_id="T1", user_id="U1", file_id="F1")
type _BrowserApp = tuple[TestClient, ViewerSessions, list[float]]


def test_exchange_sets_a_secure_cookie_for_only_this_launch(browser_app: _BrowserApp) -> None:
    client, sessions, _ = browser_app
    ticket = sessions.issue_launch(_SCOPE)
    response = client.post("/api/viewer/session", json={"ticket": ticket}, headers={"Origin": _ORIGIN})
    assert response.status_code == 200
    credentials = ViewerSessionCredentials.model_validate(response.json())
    assert credentials.launch_reference == launch_reference(ticket)
    cookie = response.headers["set-cookie"]
    assert f"Path=/api/viewer/session/{credentials.launch_reference}/" in cookie
    assert "Secure" in cookie and "HttpOnly" in cookie
    assert "SameSite=none" in cookie and "Partitioned" in cookie
    assert "domain=" not in cookie.lower()
    expiry = cookie.split("expires=", 1)[1].split(";", 1)[0]
    assert int(parsedate_to_datetime(expiry).timestamp()) == credentials.expires_at
    assert response.headers["cache-control"] == "no-store"
    replay = client.post("/api/viewer/session", json={"ticket": ticket}, headers={"Origin": _ORIGIN})
    assert replay.status_code == 401
    assert "set-cookie" not in replay.headers


def test_two_cards_resume_their_own_session_without_extending_expiry(browser_app: _BrowserApp) -> None:
    client, sessions, clock = browser_app
    first = _exchange(client, sessions.issue_launch(_SCOPE))
    second = _exchange(client, sessions.issue_launch(_SCOPE.model_copy(update={"file_id": "F2"})))
    clock[0] += 30
    for credentials in (first, second, first):
        response = client.post(
            f"/api/viewer/session/{credentials.launch_reference}/resume", headers={"Origin": _ORIGIN}
        )
        assert response.status_code == 200
        assert response.json() == credentials.model_dump()
        assert response.headers["cache-control"] == "no-store"
        assert "set-cookie" not in response.headers
    mismatched = client.post(
        f"/api/viewer/session/{first.launch_reference}/resume",
        headers={"Origin": _ORIGIN, "Cookie": f"{_COOKIE}={second.token}"},
    )
    assert mismatched.status_code == 401


@pytest.mark.parametrize("browser_app", [_ORIGIN + "/", "https://VIEWER.EXAMPLE.COM", _ORIGIN + ":443"], indirect=True)
def test_browser_origin_matches_equivalent_configured_urls(browser_app: _BrowserApp) -> None:
    client, sessions, _ = browser_app
    credentials = _exchange(client, sessions.issue_launch(_SCOPE))
    assert len(client.cookies.jar) == 1
    response = client.post(f"/api/viewer/session/{credentials.launch_reference}/resume", headers={"Origin": _ORIGIN})
    assert response.status_code == 200
    assert response.json() == credentials.model_dump()


@pytest.mark.parametrize("origin", [None, "null", "https://other.example.com"])
def test_other_origins_get_no_cookie_and_cannot_resume(browser_app: _BrowserApp, origin: str | None) -> None:
    client, sessions, _ = browser_app
    headers = {"Origin": origin} if origin is not None else {}
    exchange = client.post("/api/viewer/session", json={"ticket": sessions.issue_launch(_SCOPE)}, headers=headers)
    assert exchange.status_code == 200
    assert "set-cookie" not in exchange.headers
    credentials = _exchange(client, sessions.issue_launch(_SCOPE))
    resume = client.post(f"/api/viewer/session/{credentials.launch_reference}/resume", headers=headers)
    assert resume.status_code == 403
    assert resume.headers["cache-control"] == "no-store"


def test_public_reference_and_cookie_do_not_replace_bearer_api_authorization(browser_app: _BrowserApp) -> None:
    client, sessions, _ = browser_app
    reference = launch_reference(sessions.issue_launch(_SCOPE))
    assert client.post(f"/api/viewer/session/{reference}/resume", headers={"Origin": _ORIGIN}).status_code == 401
    credentials = _exchange(client, sessions.issue_launch(_SCOPE))
    response = client.get("/api/viewer/session", headers={"Cookie": f"{_COOKIE}={credentials.token}"})
    assert response.status_code == 401


@pytest.mark.parametrize("end", ["expired", "revoked"])
def test_old_browser_credentials_cannot_resume(browser_app: _BrowserApp, end: str) -> None:
    client, sessions, clock = browser_app
    credentials = _exchange(client, sessions.issue_launch(_SCOPE))
    if end == "expired":
        clock[0] += 601
    else:
        sessions.revoke(credentials.token)
    response = client.post(f"/api/viewer/session/{credentials.launch_reference}/resume", headers={"Origin": _ORIGIN})
    assert _COOKIE in response.request.headers.get("cookie", "")
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers


@pytest.fixture
def browser_app(request: pytest.FixtureRequest) -> Iterator[_BrowserApp]:
    clock = [time()]
    sessions = ViewerSessions(b"s" * 32, max_sessions=2, wall_clock=lambda: clock[0], cache_clock=lambda: clock[0])
    viewer_api = FastAPI()
    origin: str = getattr(request, "param", _ORIGIN)
    viewer_api.include_router(create_viewer_auth_router(sessions, prefix="", viewer_origin=origin))
    app = FastAPI()
    app.mount("/api/viewer", viewer_api)
    with TestClient(app, base_url=_ORIGIN) as client:
        yield client, sessions, clock


def _exchange(client: TestClient, ticket: str) -> ViewerSessionCredentials:
    response = client.post("/api/viewer/session", json={"ticket": ticket}, headers={"Origin": _ORIGIN})
    assert response.status_code == 200
    return ViewerSessionCredentials.model_validate(response.json())
