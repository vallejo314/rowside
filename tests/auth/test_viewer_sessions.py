"""Check one-time launch exchange and scoped bearer-session behavior."""

from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from secrets import token_urlsafe
from threading import Event

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from rowside.auth.api import (
    create_viewer_auth_router,
    database_identity_from_authorization,
    viewer_scope_from_authorization,
)
from rowside.auth.viewer_sessions import (
    InvalidLaunchTicketError,
    InvalidViewerSessionError,
    ViewerCapacityError,
    ViewerSessions,
)
from rowside.domain.viewer_launch import SlackThread, ViewerLaunchContext
from rowside.domain.viewer_scope import DatabaseViewerScope, ViewerScope


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def wall(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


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
    with pytest.raises(InvalidLaunchTicketError):
        sessions.exchange(ticket)
    with pytest.raises(InvalidLaunchTicketError):
        sessions.inspect_launch(ticket)


def test_tampering_does_not_consume_the_valid_ticket() -> None:
    clock = _Clock()
    sessions = _sessions(clock)
    ticket = sessions.issue_launch(_scope("U123", "F123"))
    version, nonce, expiration, signature = ticket.split(".")

    with pytest.raises(InvalidLaunchTicketError):
        sessions.exchange(f"{version}.{nonce}.{int(expiration) + 1}.{signature}")
    with pytest.raises(InvalidLaunchTicketError):
        sessions.exchange(f"{version}.{nonce}.{expiration}.{'0' * 64}")
    assert sessions.exchange(ticket).token


def test_launch_and_session_expire_without_reuse() -> None:
    clock = _Clock()
    sessions = _sessions(clock)
    expired_ticket = sessions.issue_launch(_scope("U123", "F123"))
    clock.advance(121)
    with pytest.raises(InvalidLaunchTicketError):
        sessions.exchange(expired_ticket)

    credentials = sessions.exchange(sessions.issue_launch(_scope("U123", "F123")))
    clock.advance(600)
    with pytest.raises(InvalidViewerSessionError):
        sessions.authenticate(credentials.token)


def test_sessions_keep_users_and_files_separate_and_can_be_revoked() -> None:
    sessions = _sessions(_Clock())
    first = sessions.exchange(sessions.issue_launch(_scope("U123", "F123")))
    second = sessions.exchange(sessions.issue_launch(_scope("U999", "F999")))

    assert sessions.authenticate(first.token) == _scope("U123", "F123")
    assert sessions.authenticate(second.token) == _scope("U999", "F999")
    sessions.revoke(first.token)
    with pytest.raises(InvalidViewerSessionError):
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


@pytest.mark.parametrize("source_kind", ["file", "database"])
def test_http_overload_keeps_existing_session_and_launch(source_kind: str) -> None:
    clock = _Clock()
    sessions = ViewerSessions(b"k" * 32, max_sessions=1, wall_clock=clock.wall, cache_clock=clock.monotonic)
    first = sessions.exchange(sessions.issue_launch(_scope("U123", "F123")))
    pending_scope = (
        _scope("U999", "F999") if source_kind == "file" else DatabaseViewerScope(team_id="T123", user_id="U999")
    )
    pending = sessions.issue_launch(pending_scope)
    app = FastAPI()
    app.include_router(create_viewer_auth_router(sessions))

    with TestClient(app) as client:
        response = client.post("/api/viewer/session", json={"ticket": pending})
        assert response.status_code == 503
        assert response.json() == {"detail": "Viewer capacity reached; retry", "code": "viewer_capacity"}
        assert response.headers["retry-after"] == "1"
        assert response.headers["cache-control"] == "no-store"
        assert sessions.inspect_launch(pending) == pending_scope
        assert sessions.authenticate(first.token) == _scope("U123", "F123")
        sessions.revoke(first.token)
        retried = client.post("/api/viewer/session", json={"ticket": pending})
        assert retried.status_code == 200
        assert sessions.authenticate_identity(retried.json()["token"]).scope == pending_scope
        assert client.post("/api/viewer/session", json={"ticket": pending}).status_code == 401


@pytest.mark.parametrize("operation", ["inspect_launch", "exchange"])
def test_launch_expiry_is_rechecked_after_waiting_for_the_lock(monkeypatch: pytest.MonkeyPatch, operation: str) -> None:
    clock = _Clock()
    clock.advance(0.75)
    sessions = ViewerSessions(b"k" * 32, launch_ttl_seconds=10, wall_clock=clock.wall, cache_clock=clock.monotonic)
    ticket = sessions.issue_launch(_scope("U123", "F123"))
    clock.advance(9)
    validated = Event()
    validate_ticket = sessions._validated_ticket

    def validate(value: str) -> tuple[str, int]:
        result = validate_ticket(value)
        validated.set()
        return result

    monkeypatch.setattr(sessions, "_validated_ticket", validate)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with sessions._lock:
            pending = pool.submit(getattr(sessions, operation), ticket)
            assert validated.wait(2)
            clock.advance(0.25)
        with pytest.raises(InvalidLaunchTicketError):
            pending.result(timeout=2)


@pytest.mark.parametrize("credential", ["launch", "session"])
def test_wall_clock_expiry_releases_capacity_before_cache_ttl(credential: str) -> None:
    clock = _Clock()
    clock.advance(0.75)
    sessions = ViewerSessions(
        b"k" * 32,
        launch_ttl_seconds=10,
        session_ttl_seconds=10,
        max_launches=1,
        max_sessions=1,
        wall_clock=clock.wall,
        cache_clock=clock.monotonic,
    )
    old_ticket = sessions.issue_launch(_scope("U123", "F123"))
    old_token = sessions.exchange(old_ticket).token if credential == "session" else None
    clock.advance(9.25)
    new_scope = _scope("U999", "F999")
    new_ticket = sessions.issue_launch(new_scope)
    if old_token is not None:
        new_token = sessions.exchange(new_ticket).token
        assert sessions.authenticate(new_token) == new_scope
        with pytest.raises(InvalidViewerSessionError):
            sessions.authenticate(old_token)
    else:
        assert sessions.inspect_launch(new_ticket) == new_scope
        with pytest.raises(InvalidLaunchTicketError):
            sessions.inspect_launch(old_ticket)


@pytest.mark.parametrize("operation", ["inspect_launch", "exchange"])
def test_launch_cannot_return_after_observed_expiry_and_wall_clock_rollback(operation: str) -> None:
    wall = [1_000_000.0]
    sessions = ViewerSessions(b"k" * 32, launch_ttl_seconds=10, wall_clock=lambda: wall[0], cache_clock=lambda: 0.0)
    ticket = sessions.issue_launch(_scope("U123", "F123"))
    wall[0] += 11
    with pytest.raises(InvalidLaunchTicketError):
        getattr(sessions, operation)(ticket)
    wall[0] -= 11
    with pytest.raises(InvalidLaunchTicketError):
        sessions.exchange(ticket)


def test_failed_token_generation_keeps_the_pending_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = _sessions(_Clock())
    scope = _scope("U123", "F123")
    context = ViewerLaunchContext(thread=SlackThread(channel_id="C123", thread_ts="123.456"), shared_view_id="a" * 32)
    ticket = sessions.issue_launch(scope, context)

    def fail(_bytes: int) -> str:
        raise OSError("entropy temporarily unavailable")

    with monkeypatch.context() as patch:
        patch.setattr("rowside.auth.viewer_sessions.secrets.token_urlsafe", fail)
        with pytest.raises(OSError, match="entropy"):
            sessions.exchange(ticket)
    assert sessions.inspect_launch(ticket) == scope
    identity = sessions.authenticate_identity(sessions.exchange(ticket).token)
    assert identity.scope == scope
    assert identity.launch == context


def test_concurrent_exchange_has_exactly_one_winner(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = _sessions(_Clock())
    scope = _scope("U123", "F123")
    ticket = sessions.issue_launch(scope)
    generating, second_validated, release = Event(), Event(), Event()
    validate_ticket = sessions._validated_ticket

    def validate(value: str) -> tuple[str, int]:
        result = validate_ticket(value)
        if generating.is_set():
            second_validated.set()
        return result

    def generate(size: int) -> str:
        if not generating.is_set():
            generating.set()
            assert release.wait(3)
        return token_urlsafe(size)

    monkeypatch.setattr(sessions, "_validated_ticket", validate)
    monkeypatch.setattr("rowside.auth.viewer_sessions.secrets.token_urlsafe", generate)

    def exchange() -> str | None:
        try:
            return sessions.exchange(ticket).token
        except InvalidLaunchTicketError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(exchange)
        try:
            assert generating.wait(2)
            second = pool.submit(exchange)
            assert second_validated.wait(2)
            try:
                second.result(timeout=0.1)
            except FutureTimeoutError:
                pass
        finally:
            release.set()
        tokens = [token for future in (first, second) if (token := future.result(timeout=2)) is not None]
    assert len(tokens) == 1
    assert sessions.authenticate(tokens[0]) == scope


@pytest.mark.parametrize("credential", ["launch", "session"])
def test_monotonic_expiry_still_bounds_lifetime_after_wall_clock_rollback(credential: str) -> None:
    wall, monotonic = [1_000_000.0], [0.0]
    sessions = ViewerSessions(
        b"k" * 32,
        launch_ttl_seconds=10,
        session_ttl_seconds=10,
        wall_clock=lambda: wall[0],
        cache_clock=lambda: monotonic[0],
    )
    ticket = sessions.issue_launch(_scope("U123", "F123"))
    token = sessions.exchange(ticket).token if credential == "session" else None
    wall[0] -= 1000
    monotonic[0] += 10
    if token is None:
        with pytest.raises(InvalidLaunchTicketError):
            sessions.exchange(ticket)
    else:
        with pytest.raises(InvalidViewerSessionError):
            sessions.authenticate(token)


def test_http_exchange_reclaims_expired_sessions_without_revocation() -> None:
    clock = _Clock()
    clock.advance(0.75)
    sessions = ViewerSessions(
        b"k" * 32,
        session_ttl_seconds=10,
        max_sessions=1,
        wall_clock=clock.wall,
        cache_clock=clock.monotonic,
    )
    first = sessions.exchange(sessions.issue_launch(_scope("U123", "F123")))
    clock.advance(9.25)
    scope = _scope("U999", "F999")
    ticket = sessions.issue_launch(scope)
    app = FastAPI()
    app.include_router(create_viewer_auth_router(sessions))
    with TestClient(app) as client:
        exchange = client.post("/api/viewer/session", json={"ticket": ticket})
        assert exchange.status_code == 200
        assert exchange.headers["cache-control"] == "no-store"
        current = client.get("/api/viewer/session", headers={"Authorization": f"Bearer {exchange.json()['token']}"})
        assert current.json() == scope.model_dump()
        assert client.get("/api/viewer/session", headers={"Authorization": f"Bearer {first.token}"}).status_code == 401


def _sessions(clock: _Clock) -> ViewerSessions:
    return ViewerSessions(b"k" * 32, wall_clock=clock.wall, cache_clock=clock.monotonic)


def _scope(user_id: str, file_id: str) -> ViewerScope:
    return ViewerScope(team_id="T123", user_id=user_id, file_id=file_id)
