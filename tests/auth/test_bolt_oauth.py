"""Check Bolt's user OAuth flow and Work Object token lookup."""

import asyncio
import logging
import sqlite3
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from slack_parquet_viewer.auth.bolt_oauth import BoltUserOAuth, create_bolt_user_oauth
from slack_parquet_viewer.auth.slack_oauth_api import create_slack_oauth_router
from slack_parquet_viewer.domain.work_object_open import WorkObjectOpen
from slack_parquet_viewer.slack.file_access import APP_FILE_REF_TYPE


def test_bolt_stores_the_user_grant_after_browser_state_validation(tmp_path: Path) -> None:
    slack = _slack_client()
    oauth = _oauth(tmp_path, slack)
    start_url = asyncio.run(oauth.auth_url_for(_opened()))
    app = FastAPI()
    app.include_router(create_slack_oauth_router(oauth))

    with TestClient(app, base_url="https://viewer.example.com") as client:
        start = client.get(_local_path(start_url), follow_redirects=False)
        authorize = urlsplit(start.headers["location"])
        state = parse_qs(authorize.query)["state"][0]
        callback = client.get(
            "/slack/oauth_redirect", params={"state": state, "code": "oauth-code"}, follow_redirects=False
        )
        complete = client.get(callback.headers["location"])
        replay = client.get(
            "/slack/oauth_redirect", params={"state": state, "code": "oauth-code"}, follow_redirects=False
        )

    assert start_url == "https://viewer.example.com/slack/install?team=T123"
    assert start.status_code == 302
    assert (authorize.scheme, authorize.netloc, authorize.path) == ("https", "slack.com", "/oauth/v2/authorize")
    assert parse_qs(authorize.query)["user_scope"] == ["files:read"]
    assert parse_qs(authorize.query)["team"] == ["T123"]
    assert parse_qs(authorize.query)["redirect_uri"] == ["https://viewer.example.com/slack/oauth_redirect"]
    assert start.headers["cache-control"] == "no-store"
    assert callback.status_code == 303
    assert callback.headers["location"] == "/slack/auth/complete"
    assert "oauth-code" not in callback.headers["location"]
    assert complete.status_code == 200
    assert "reopen" in complete.text
    assert replay.status_code == 400
    slack.oauth_v2_access.assert_awaited_once_with(
        code="oauth-code",
        client_id="test-client-id",
        client_secret="test-client-secret",
        redirect_uri="https://viewer.example.com/slack/oauth_redirect",
    )
    assert asyncio.run(oauth.user_token_for("T123", "U123")) == "xoxp-example"
    assert asyncio.run(oauth.user_token_for("T123", "U999")) is None
    assert asyncio.run(oauth.user_token_for("T999", "U123")) is None


def test_callback_from_another_browser_does_not_exchange_code(tmp_path: Path) -> None:
    slack = _slack_client()
    oauth = _oauth(tmp_path, slack)
    app = FastAPI()
    app.include_router(create_slack_oauth_router(oauth))

    with TestClient(app, base_url="https://viewer.example.com") as first_browser:
        start = first_browser.get(_local_path(asyncio.run(oauth.auth_url_for(_opened()))), follow_redirects=False)
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    with TestClient(app, base_url="https://viewer.example.com") as other_browser:
        callback = other_browser.get("/slack/oauth_redirect", params={"state": state, "code": "oauth-code"})

    assert callback.status_code == 400
    slack.oauth_v2_access.assert_not_awaited()


def test_pending_state_cap_preserves_the_first_authorization(tmp_path: Path) -> None:
    slack = _slack_client()
    oauth = _oauth(tmp_path, slack, max_pending_states=1)
    app = FastAPI()
    app.include_router(create_slack_oauth_router(oauth))

    with TestClient(app, base_url="https://viewer.example.com") as client:
        first = client.get("/slack/install?team=T123", follow_redirects=False)
        state = parse_qs(urlsplit(first.headers["location"]).query)["state"][0]
        full = client.get("/slack/install?team=T123", follow_redirects=False)
        callback = client.get(
            "/slack/oauth_redirect", params={"state": state, "code": "oauth-code"}, follow_redirects=False
        )
        after_consume = client.get("/slack/install?team=T123", follow_redirects=False)

    assert first.status_code == 302
    assert full.status_code == 503
    assert full.headers["retry-after"] == "1"
    assert callback.status_code == 303
    assert after_consume.status_code == 302
    assert asyncio.run(oauth.user_token_for("T123", "U123")) == "xoxp-example"


def test_expired_states_are_pruned_before_the_next_install(tmp_path: Path) -> None:
    oauth = _oauth(tmp_path, _slack_client(), max_pending_states=1)
    app = FastAPI()
    app.include_router(create_slack_oauth_router(oauth))
    database = tmp_path / "oauth.sqlite3"

    with TestClient(app, base_url="https://viewer.example.com") as client:
        first = client.get("/slack/install?team=T123", follow_redirects=False)
        old_state = parse_qs(urlsplit(first.headers["location"]).query)["state"][0]
        with sqlite3.connect(database) as connection:
            connection.execute("UPDATE oauth_states SET expire_at = 0 WHERE state = ?", (old_state,))
        next_install = client.get("/slack/install?team=T123", follow_redirects=False)

    assert next_install.status_code == 302
    with sqlite3.connect(database) as connection:
        states = [row[0] for row in connection.execute("SELECT state FROM oauth_states")]
    assert len(states) == 1
    assert old_state not in states


@pytest.mark.parametrize("query", ["team=T123%26redirect_uri%3Dhttps%3A%2F%2Fevil.example", "team=T123&team=T999"])
def test_install_route_rejects_injected_or_duplicate_team(tmp_path: Path, query: str) -> None:
    oauth = _oauth(tmp_path, _slack_client())
    app = FastAPI()
    app.include_router(create_slack_oauth_router(oauth))

    with TestClient(app, base_url="https://viewer.example.com") as client:
        result = client.get(f"/slack/install?{query}", follow_redirects=False)

    assert result.status_code in (400, 422)
    assert "location" not in result.headers


def test_token_without_files_read_is_not_used_for_a_file_click(tmp_path: Path) -> None:
    slack = _slack_client()
    slack.oauth_v2_access.return_value["authed_user"]["scope"] = "chat:write"
    oauth = _oauth(tmp_path, slack)
    app = FastAPI()
    app.include_router(create_slack_oauth_router(oauth))

    with TestClient(app, base_url="https://viewer.example.com") as client:
        start = client.get(_local_path(asyncio.run(oauth.auth_url_for(_opened()))), follow_redirects=False)
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        callback = client.get("/slack/oauth_redirect", params={"state": state, "code": "oauth-code"})

    assert callback.status_code == 400
    assert asyncio.run(oauth.user_token_for("T123", "U123")) is None
    assert (
        asyncio.run(
            oauth.flow.settings.installation_store.async_find_installation(
                enterprise_id=None, team_id="T123", user_id="U123"
            )
        )
        is None
    )


def test_authorizing_another_user_does_not_satisfy_the_original_click(tmp_path: Path) -> None:
    slack = _slack_client()
    slack.oauth_v2_access.return_value["authed_user"]["id"] = "U999"
    oauth = _oauth(tmp_path, slack)
    app = FastAPI()
    app.include_router(create_slack_oauth_router(oauth))

    with TestClient(app, base_url="https://viewer.example.com") as client:
        start = client.get(_local_path(asyncio.run(oauth.auth_url_for(_opened()))), follow_redirects=False)
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        callback = client.get("/slack/oauth_redirect", params={"state": state, "code": "oauth-code"})

    assert callback.status_code == 200
    assert "this account" in callback.text
    assert asyncio.run(oauth.user_token_for("T123", "U123")) is None
    assert asyncio.run(oauth.user_token_for("T123", "U999")) == "xoxp-example"


def test_failed_exchange_does_not_log_oauth_code(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    slack = _slack_client()
    response = Mock(status_code=200)
    response.get.return_value = "invalid_code"
    slack.oauth_v2_access.side_effect = SlackApiError("Slack denied code", response)  # type: ignore[no-untyped-call]
    oauth = _oauth(tmp_path, slack)
    app = FastAPI()
    app.include_router(create_slack_oauth_router(oauth))

    with TestClient(app, base_url="https://viewer.example.com") as client:
        start = client.get(_local_path(asyncio.run(oauth.auth_url_for(_opened()))), follow_redirects=False)
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        with caplog.at_level(logging.WARNING, logger="slack_parquet_viewer.auth.bolt_oauth"):
            callback = client.get(
                "/slack/oauth_redirect", params={"state": state, "code": "private-oauth-code"}, follow_redirects=False
            )

    assert callback.status_code == 400
    assert "private-oauth-code" not in caplog.text
    assert "Slack OAuth code exchange failed" in caplog.text
    assert asyncio.run(oauth.user_token_for("T123", "U123")) is None


@pytest.mark.parametrize(
    "origin", ["http://viewer.example.com", "https://user@viewer.example.com", "https://viewer.example.com/path"]
)
def test_bolt_oauth_requires_plain_https_origin(origin: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="HTTPS origin"):
        _oauth(tmp_path, _slack_client(), viewer_origin=origin)


def _oauth(
    tmp_path: Path,
    slack: AsyncMock,
    *,
    viewer_origin: str = "https://viewer.example.com",
    max_pending_states: int = 1024,
) -> BoltUserOAuth:
    return create_bolt_user_oauth(
        client_id="test-client-id",
        client_secret="test-client-secret",
        viewer_origin=viewer_origin,
        database=tmp_path / "oauth.sqlite3",
        slack_client=cast(AsyncWebClient, slack),
        max_pending_states=max_pending_states,
    )


def _slack_client() -> AsyncMock:
    client = AsyncMock(spec=AsyncWebClient)
    client.oauth_v2_access.return_value = {
        "ok": True,
        "app_id": "A123",
        "team": {"id": "T123"},
        "authed_user": {"id": "U123", "scope": "files:read", "access_token": "xoxp-example", "token_type": "user"},
    }
    return client


def _local_path(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}"


def _opened() -> WorkObjectOpen:
    return WorkObjectOpen(
        team_id="T123",
        user_id="U123",
        entity_id="F123",
        entity_type=APP_FILE_REF_TYPE,
        entity_url="https://viewer.example.com/files/F123",
        channel_id="C123",
        message_ts="123.456",
        trigger_id="trigger-123",
    )
