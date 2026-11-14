"""Keep SQLite waits off the event loop without weakening OAuth store behavior."""

import asyncio
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing
from pathlib import Path
from threading import Event, get_ident

import pytest
from slack_sdk.oauth.installation_store import Bot, Installation

from rowside.auth.bolt_installation_store import AsyncSQLiteInstallationStore
from rowside.auth.bolt_oauth import create_bolt_user_oauth
from rowside.auth.bolt_state_store import BoundedSQLiteOAuthStateStore, OAuthStateCapacityError


@pytest.mark.parametrize("operation", ["issue", "consume", "save", "find_installation", "save_bot", "find_bot"])
def test_store_sqlite_waits_allow_another_event_loop_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    async def exercise() -> None:
        oauth = create_bolt_user_oauth(
            client_id="test-client",
            client_secret="test-secret",
            viewer_origin="https://viewer.example.com",
            database=tmp_path / "oauth.sqlite3",
        )
        state_store = oauth.flow.settings.state_store
        installation_store = oauth.flow.settings.installation_store
        assert isinstance(state_store, BoundedSQLiteOAuthStateStore)
        assert isinstance(installation_store, AsyncSQLiteInstallationStore)
        state = await state_store.async_issue()
        installation = _installation("U123")
        bot = Bot(
            app_id="A123", team_id="T123", bot_token="xoxb-example", bot_id="B123", bot_user_id="Ubot", installed_at=1.0
        )
        await installation_store.async_save(installation)
        await installation_store.async_save_bot(bot)
        store = state_store if operation in ("issue", "consume") else installation_store
        operations: dict[str, Callable[[], Awaitable[object]]] = {
            "issue": state_store.async_issue,
            "consume": lambda: state_store.async_consume(state),
            "save": lambda: installation_store.async_save(installation),
            "find_installation": lambda: installation_store.async_find_installation(
                enterprise_id=None, team_id="T123", user_id="U123"
            ),
            "save_bot": lambda: installation_store.async_save_bot(bot),
            "find_bot": lambda: installation_store.async_find_bot(enterprise_id=None, team_id="T123"),
        }
        loop = asyncio.get_running_loop()
        loop_thread = get_ident()
        entered = asyncio.Event()
        release = Event()
        original_connect = store.connect

        def blocked_connect() -> sqlite3.Connection:
            assert get_ident() != loop_thread
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(2):
                raise AssertionError("The event loop did not release the SQLite operation")
            return original_connect()

        monkeypatch.setattr(store, "connect", blocked_connect)
        task = asyncio.ensure_future(operations[operation]())
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            assert not task.done()

            async def unrelated_request() -> None:
                release.set()

            await asyncio.create_task(unrelated_request())
            result = await asyncio.wait_for(task, timeout=2)
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
        if operation == "consume":
            assert result is True
        elif operation == "issue":
            assert isinstance(result, str) and result != state
        elif operation == "find_installation":
            assert isinstance(result, Installation) and result.user_token == "xoxp-example"
        elif operation == "find_bot":
            assert isinstance(result, Bot) and result.bot_token == "xoxb-example"
        else:
            assert result is None

    asyncio.run(exercise())


def test_concurrent_state_issuance_preserves_capacity_and_single_use(tmp_path: Path) -> None:
    store = BoundedSQLiteOAuthStateStore(
        database=str(tmp_path / "states.sqlite3"), expiration_seconds=600, max_pending=1
    )

    async def exercise() -> None:
        attempts = await asyncio.gather(*(store.async_issue() for _ in range(12)), return_exceptions=True)
        states = [value for value in attempts if isinstance(value, str)]
        assert len(states) == 1
        assert sum(isinstance(value, OAuthStateCapacityError) for value in attempts) == 11
        assert sorted(await asyncio.gather(*(store.async_consume(states[0]) for _ in range(12)))) == [False] * 11 + [
            True
        ]
        replacement = await store.async_issue()
        assert replacement != states[0]
        assert await store.async_consume(replacement)

    asyncio.run(exercise())


def test_concurrent_installation_saves_initialize_once_and_preserve_user_scope(tmp_path: Path) -> None:
    store = AsyncSQLiteInstallationStore(database=str(tmp_path / "installations.sqlite3"), client_id="test-client")

    async def exercise() -> None:
        await asyncio.gather(*(store.async_save(_installation(f"U{index}")) for index in range(8)))
        for index in range(8):
            installation = await store.async_find_installation(enterprise_id=None, team_id="T123", user_id=f"U{index}")
            assert installation is not None
            assert installation.user_id == f"U{index}"
            assert installation.user_token == "xoxp-example"
        assert await store.async_find_installation(enterprise_id=None, team_id="T999", user_id="U0") is None

    asyncio.run(exercise())


@pytest.mark.parametrize("kind", ["state", "installation"])
@pytest.mark.parametrize("rollback", [False, True])
def test_operation_connections_close_after_commit_or_rollback(tmp_path: Path, kind: str, rollback: bool) -> None:
    database = tmp_path / "oauth.sqlite3"
    store = (
        BoundedSQLiteOAuthStateStore(database=str(database), expiration_seconds=600, max_pending=2)
        if kind == "state"
        else AsyncSQLiteInstallationStore(database=str(database), client_id="client")
    )
    with closing(store.connect()) as setup:
        setup.execute("CREATE TABLE probe (value INTEGER)")
        setup.commit()
    connection = store.connect()
    try:
        if rollback:
            with pytest.raises(RuntimeError, match="rollback"):
                with connection:
                    connection.execute("INSERT INTO probe VALUES (1)")
                    raise RuntimeError("rollback")
        else:
            with connection:
                connection.execute("INSERT INTO probe VALUES (1)")
        with closing(sqlite3.connect(database)) as check:
            assert check.execute("SELECT count(*) FROM probe").fetchone() == (0 if rollback else 1,)
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")
    finally:
        connection.close()


def test_state_diagnostics_do_not_expose_issued_state(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    store = BoundedSQLiteOAuthStateStore(
        database=str(tmp_path / "state.sqlite3"), expiration_seconds=600, max_pending=2
    )
    with caplog.at_level(logging.DEBUG, logger=store.logger.name):
        state = store.issue()
        assert store.consume(state)
    assert state not in caplog.text
    assert "Slack OAuth state issued" in caplog.text
    assert "Slack OAuth state lookup completed" in caplog.text


def test_state_lookup_failure_does_not_log_state_or_storage_details(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = BoundedSQLiteOAuthStateStore(
        database=str(tmp_path / "state.sqlite3"), expiration_seconds=600, max_pending=2
    )

    def fail_connect() -> sqlite3.Connection:
        raise OSError("private-storage-message")

    monkeypatch.setattr(store, "connect", fail_connect)
    with caplog.at_level(logging.WARNING, logger=store.logger.name):
        assert not store.consume("private-state")
    assert "private-state" not in caplog.text
    assert "private-storage-message" not in caplog.text
    assert "Slack OAuth state lookup failed" in caplog.text


def _installation(user_id: str) -> Installation:
    return Installation(
        app_id="A123",
        team_id="T123",
        user_id=user_id,
        user_token="xoxp-example",
        user_scopes=["files:read"],
        bot_scopes=[],
    )
