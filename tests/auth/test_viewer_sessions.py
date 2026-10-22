"""Check one-time launch exchange and scoped bearer-session behavior."""

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from rowside.auth.api import (
    create_viewer_auth_router,
    database_identity_from_authorization,
    viewer_scope_from_authorization,
)
from rowside.auth.viewer_sessions import (
    InvalidLaunchTicket,
    InvalidViewerSession,
    ViewerCapacityError,
    ViewerSessions,
)
from rowside.domain.viewer_scope import DatabaseViewerScope, ViewerScope


def test_launch_is_opaque_one_time_and_returns_its_assigned_scope() -> None:
    clock = _Clock()
    sessions = _sessions(clock)
    scope = _scope("U123", "F123")

    ticket = sessions.issue_launch(scope)
    assert "U123" not in ticket
    assert "F123" not in ticket
    assert sessions.inspect_launch(ticket) == scope
    credentials = sessions.exchange(ticket)

    assert sessions.authenticate(credentials.token) == scope
    assert credentials.expires_at == 1_000_600
    with pytest.raises(InvalidLaunchTicket):
        sessions.exchange(ticket)
    with pytest.raises(InvalidLaunchTicket):
        sessions.inspect_launch(ticket)


def test_tampering_does_not_consume_the_valid_ticket() -> None:
    clock = _Clock()
    sessions = _sessions(clock)
    ticket = sessions.issue_launch(_scope("U123", "F123"))
    version, nonce, expiration, signature = ticket.split(".")

    with pytest.raises(InvalidLaunchTicket):
        sessions.exchange(f"{version}.{nonce}.{int(expiration) + 1}.{signature}")
    with pytest.raises(InvalidLaunchTicket):
        sessions.exchange(f"{version}.{nonce}.{expiration}.{'0' * 64}")
    assert sessions.exchange(ticket).token


def test_launch_and_session_expire_without_reuse() -> None:
    clock = _Clock()
    sessions = _sessions(clock)
    expired_ticket = sessions.issue_launch(_scope("U123", "F123"))
    clock.advance(121)
    with pytest.raises(InvalidLaunchTicket):
        sessions.exchange(expired_ticket)

    credentials = sessions.exchange(sessions.issue_launch(_scope("U123", "F123")))
    clock.advance(600)
    with pytest.raises(InvalidViewerSession):
        sessions.authenticate(credentials.token)


def test_sessions_keep_users_and_files_separate_and_can_be_revoked() -> None:
    sessions = _sessions(_Clock())
    first = sessions.exchange(sessions.issue_launch(_scope("U123", "F123")))
    second = sessions.exchange(sessions.issue_launch(_scope("U999", "F999")))

    assert sessions.authenticate(first.token) == _scope("U123", "F123")
    assert sessions.authenticate(second.token) == _scope("U999", "F999")
    sessions.revoke(first.token)
    with pytest.raises(InvalidViewerSession):
        sessions.authenticate(first.token)
    assert sessions.authenticate(second.token) == _scope("U999", "F999")


def test_viewer_auth_routes_require_the_exchanged_bearer() -> None:
    sessions = _sessions(_Clock())
    app = FastAPI()
    app.include_router(create_viewer_auth_router(sessions))
    scope = _scope("U123", "F123")
    ticket = sessions.issue_launch(scope)

    with TestClient(app) as client:
        assert client.get("/api/viewer/session").status_code == 401
        exchange = client.post("/api/viewer/session", json={"ticket": ticket})
        assert exchange.status_code == 200
        assert exchange.headers["cache-control"] == "no-store"
        bearer = exchange.json()["token"]
        current = client.get("/api/viewer/session", headers={"Authorization": f"Bearer {bearer}"})
        assert current.status_code == 200
        assert current.headers["cache-control"] == "no-store"
        assert current.json() == scope.model_dump()
        assert client.post("/api/viewer/session", json={"ticket": ticket}).status_code == 401
        assert client.get("/api/viewer/session", headers={"Authorization": "Basic test"}).status_code == 401
        assert client.get("/api/viewer/session", headers={"Authorization": "Bearer unknown"}).status_code == 401


def test_auth_helper_rejects_wrong_bearer_scope() -> None:
    sessions = _sessions(_Clock())
    credentials = sessions.exchange(sessions.issue_launch(_scope("U123", "F123")))

    assert viewer_scope_from_authorization(f"Bearer {credentials.token}", sessions) == _scope("U123", "F123")
    with pytest.raises(HTTPException) as error:
        viewer_scope_from_authorization("Bearer not-a-session", sessions)
    assert error.value.status_code == 401


def test_database_and_file_bearers_cannot_cross_source_routes() -> None:
    sessions = _sessions(_Clock())
    file_token = sessions.exchange(sessions.issue_launch(_scope("U123", "F123"))).token
    db_scope = DatabaseViewerScope(team_id="T123", user_id="U123")
    db_ticket = sessions.issue_launch(db_scope)
    assert sessions.inspect_launch(db_ticket) == db_scope
    db_token = sessions.exchange(db_ticket).token

    assert database_identity_from_authorization(f"Bearer {db_token}", sessions).scope == db_scope
    with pytest.raises(HTTPException) as file_error:
        viewer_scope_from_authorization(f"Bearer {db_token}", sessions)
    with pytest.raises(HTTPException) as db_error:
        database_identity_from_authorization(f"Bearer {file_token}", sessions)
    assert file_error.value.status_code == db_error.value.status_code == 403


def test_session_limits_are_bounded() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        ViewerSessions(b"short")
    with pytest.raises(ValueError, match="Launch lifetime"):
        ViewerSessions(b"k" * 32, launch_ttl_seconds=601)
    with pytest.raises(ValueError, match="Session lifetime"):
        ViewerSessions(b"k" * 32, session_ttl_seconds=601)


def test_capacity_rejects_new_credentials_without_evicting_live_ones() -> None:
    clock = _Clock()
    sessions = ViewerSessions(
        b"k" * 32, max_launches=1, max_sessions=1, wall_clock=clock.wall, cache_clock=clock.monotonic
    )
    first_ticket = sessions.issue_launch(_scope("U123", "F123"))
    with pytest.raises(ViewerCapacityError):
        sessions.issue_launch(_scope("U999", "F999"))

    first_session = sessions.exchange(first_ticket)
    second_ticket = sessions.issue_launch(_scope("U999", "F999"))
    with pytest.raises(ViewerCapacityError):
        sessions.exchange(second_ticket)
    assert sessions.authenticate(first_session.token) == _scope("U123", "F123")

    sessions.revoke(first_session.token)
    second_session = sessions.exchange(second_ticket)
    assert sessions.authenticate(second_session.token) == _scope("U999", "F999")


def test_http_overload_keeps_existing_session_and_launch() -> None:
    clock = _Clock()
    sessions = ViewerSessions(b"k" * 32, max_sessions=1, wall_clock=clock.wall, cache_clock=clock.monotonic)
    first = sessions.exchange(sessions.issue_launch(_scope("U123", "F123")))
    pending = sessions.issue_launch(_scope("U999", "F999"))
    app = FastAPI()
    app.include_router(create_viewer_auth_router(sessions))

    with TestClient(app) as client:
        response = client.post("/api/viewer/session", json={"ticket": pending})
        assert response.status_code == 503
        assert response.headers["retry-after"] == "1"
        assert sessions.authenticate(first.token) == _scope("U123", "F123")
        sessions.revoke(first.token)
        assert client.post("/api/viewer/session", json={"ticket": pending}).status_code == 200


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def wall(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _sessions(clock: _Clock) -> ViewerSessions:
    return ViewerSessions(b"k" * 32, wall_clock=clock.wall, cache_clock=clock.monotonic)


def _scope(user_id: str, file_id: str) -> ViewerScope:
    return ViewerScope(team_id="T123", user_id=user_id, file_id=file_id)
