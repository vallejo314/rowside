"""Check the Work Object auth prompt and per-user file presentation."""

import asyncio
import json
import logging
from pathlib import Path
from time import time
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientConnectionError
from fastapi import FastAPI
from fastapi.testclient import TestClient
from slack_sdk.errors import SlackApiError
from slack_sdk.signature import SignatureVerifier
from slack_sdk.web.async_client import AsyncWebClient

from slack_parquet_viewer.auth.bolt_oauth import create_bolt_user_oauth
from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.domain.work_object_open import WorkObjectOpen
from slack_parquet_viewer.slack.bolt_events import create_work_object_bolt_app
from slack_parquet_viewer.slack.events_api import create_slack_events_router
from slack_parquet_viewer.slack.file_access import APP_FILE_REF_TYPE, UserTokenLookup
from slack_parquet_viewer.slack.present_file_details import present_checked_file_details
from slack_parquet_viewer.slack.work_object_details import InvalidFileCard
from slack_parquet_viewer.slack.work_object_handler import create_work_object_handler


def test_missing_user_token_prompts_auth_without_presenting_a_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    bot = AsyncMock(spec=AsyncWebClient)
    user = _user_client()

    async def missing_token(_team: str, _user: str) -> None:
        return None

    client, verifier = _app(tmp_path, bot, user, missing_token)
    with caplog.at_level(logging.INFO, logger="slack_parquet_viewer"), client:
        response = client.post("/slack/events", content=_body(), headers=_signed_headers(verifier, _body()))

    assert response.status_code == 200
    bot.api_call.assert_awaited_once_with(
        "entity.presentDetails",
        json={
            "trigger_id": "trigger-123",
            "user_auth_required": True,
            "user_auth_url": "https://viewer.example.com/slack/install?team=T123",
        },
    )
    user.auth_test.assert_not_awaited()
    assert "work_object_open auth_prompt_presented" in caplog.text
    assert "xoxp-test" not in caplog.text
    assert "trigger-123" not in caplog.text


def test_authorized_click_presents_one_ticketed_embed(tmp_path: Path) -> None:
    bot = AsyncMock(spec=AsyncWebClient)
    user = _user_client()

    async def token_for(team: str, user_id: str) -> str:
        assert (team, user_id) == ("T123", "U123")
        return "xoxp-test"

    client, verifier = _app(tmp_path, bot, user, token_for)
    body = _body()
    with client:
        response = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert response.status_code == 200
    bot.api_call.assert_awaited_once()
    args, kwargs = bot.api_call.await_args
    assert args == ("entity.presentDetails",)
    metadata = kwargs["json"]["metadata"]
    assert metadata["url"] == "https://viewer.example.com/files/F123"
    assert "?ticket=" in metadata["entity_payload"]["attributes"]["full_size_preview"]["preview_url"]
    user.files_info.assert_awaited_once_with(file="F123")


def test_wrong_user_token_presents_restricted_error(tmp_path: Path) -> None:
    bot = AsyncMock(spec=AsyncWebClient)
    user = _user_client()
    user.auth_test.return_value = {"team_id": "T123", "user_id": "U999"}

    async def token_for(_team: str, _user: str) -> str:
        return "xoxp-wrong-user"

    client, verifier = _app(tmp_path, bot, user, token_for)
    body = _body()
    with client:
        response = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert response.status_code == 200
    bot.api_call.assert_awaited_once_with(
        "entity.presentDetails", json={"trigger_id": "trigger-123", "error": {"status": "restricted"}}
    )
    user.files_info.assert_not_awaited()


def test_expired_user_token_prompts_reauthorization(tmp_path: Path) -> None:
    bot = AsyncMock(spec=AsyncWebClient)
    user = _user_client()
    response = Mock(status_code=200)
    response.get.return_value = "token_expired"
    user.auth_test.side_effect = SlackApiError("User token expired", response)  # type: ignore[no-untyped-call]

    async def token_for(_team: str, _user: str) -> str:
        return "xoxp-expired"

    client, verifier = _app(tmp_path, bot, user, token_for)
    body = _body()
    with client:
        result = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert result.status_code == 200
    bot.api_call.assert_awaited_once_with(
        "entity.presentDetails",
        json={
            "trigger_id": "trigger-123",
            "user_auth_required": True,
            "user_auth_url": "https://viewer.example.com/slack/install?team=T123",
        },
    )
    user.files_info.assert_not_awaited()


@pytest.mark.parametrize("method", ["auth_test", "files_info"])
def test_slack_transport_failure_presents_unavailable(method: str, tmp_path: Path) -> None:
    bot = AsyncMock(spec=AsyncWebClient)
    user = _user_client()
    getattr(user, method).side_effect = ClientConnectionError("private transport detail")

    async def token_for(_team: str, _user: str) -> str:
        return "xoxp-test"

    client, verifier = _app(tmp_path, bot, user, token_for)
    body = _body()
    with client:
        result = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert result.status_code == 200
    bot.api_call.assert_awaited_once_with(
        "entity.presentDetails", json={"trigger_id": "trigger-123", "error": {"status": "internal_error"}}
    )


@pytest.mark.parametrize("has_token", [False, True])
def test_other_card_is_rejected_before_auth_or_file_lookup(has_token: bool, tmp_path: Path) -> None:
    bot = AsyncMock(spec=AsyncWebClient)
    user = _user_client()

    async def token_for(_team: str, _user: str) -> str | None:
        return "xoxp-test" if has_token else None

    client, verifier = _app(tmp_path, bot, user, token_for)
    payload = json.loads(_body())
    payload["event"]["entity_url"] = "https://other.example.com/files/F123"
    body = json.dumps(payload).encode()
    with client:
        result = client.post("/slack/events", content=body, headers=_signed_headers(verifier, body))

    assert result.status_code == 200
    bot.api_call.assert_awaited_once_with(
        "entity.presentDetails", json={"trigger_id": "trigger-123", "error": {"status": "not_found"}}
    )
    user.auth_test.assert_not_awaited()
    user.files_info.assert_not_awaited()


def test_presenter_rejects_other_card_before_issuing_ticket() -> None:
    bot = AsyncMock(spec=AsyncWebClient)
    user = _user_client()
    opened = WorkObjectOpen(
        team_id="T123",
        user_id="U123",
        entity_id="F123",
        entity_type=APP_FILE_REF_TYPE,
        entity_url="https://other.example.com/files/F123",
        channel_id="C123",
        message_ts="123.456",
        trigger_id="trigger-123",
    )

    async def present() -> None:
        await present_checked_file_details(
            opened,
            user_client=cast(AsyncWebClient, user),
            bot_client=cast(AsyncWebClient, bot),
            sessions=ViewerSessions(b"v" * 32),
            viewer_origin="https://viewer.example.com",
        )

    with pytest.raises(InvalidFileCard):
        asyncio.run(present())
    user.auth_test.assert_not_awaited()
    bot.api_call.assert_not_awaited()


def test_auth_prompt_rejects_a_non_https_url() -> None:
    bot = AsyncMock(spec=AsyncWebClient)
    user = _user_client()

    async def missing_token(_team: str, _user: str) -> None:
        return None

    async def bad_auth_url(_opened: WorkObjectOpen) -> str:
        return "http://viewer.example.com/slack/auth/start"

    handler = create_work_object_handler(
        user_token_for=missing_token,
        auth_url_for=bad_auth_url,
        bot_client=cast(AsyncWebClient, bot),
        sessions=ViewerSessions(b"v" * 32),
        viewer_origin="https://viewer.example.com",
        user_client_factory=lambda _token: cast(AsyncWebClient, user),
    )
    opened = WorkObjectOpen(
        team_id="T123",
        user_id="U123",
        entity_id="F123",
        entity_type=APP_FILE_REF_TYPE,
        entity_url="https://viewer.example.com/files/F123",
        channel_id="C123",
        message_ts="123.456",
        trigger_id="trigger-123",
    )

    async def invoke_handler() -> None:
        await handler(opened)

    with pytest.raises(ValueError, match="HTTPS"):
        asyncio.run(invoke_handler())
    bot.api_call.assert_not_awaited()


def _app(
    tmp_path: Path, bot: AsyncMock, user: AsyncMock, token_for: UserTokenLookup
) -> tuple[TestClient, SignatureVerifier]:
    verifier = SignatureVerifier("test signing secret")
    oauth = create_bolt_user_oauth(
        client_id="test-client-id",
        client_secret="test-client-secret",
        viewer_origin="https://viewer.example.com",
        database=tmp_path / "oauth.sqlite3",
    )
    handler = create_work_object_handler(
        user_token_for=token_for,
        auth_url_for=oauth.auth_url_for,
        bot_client=cast(AsyncWebClient, bot),
        sessions=ViewerSessions(b"v" * 32),
        viewer_origin="https://viewer.example.com",
        user_client_factory=lambda _token: cast(AsyncWebClient, user),
    )
    bolt_app = create_work_object_bolt_app(
        signing_secret="test signing secret",
        bot_token="xoxb-test",
        team_id="T123",
        oauth=oauth,
        on_open=handler,
        process_before_response=True,
    )
    app = FastAPI()
    app.include_router(create_slack_events_router(bolt_app))
    return TestClient(app), verifier


def _user_client() -> AsyncMock:
    client = AsyncMock(spec=AsyncWebClient)
    client.auth_test.return_value = {"team_id": "T123", "user_id": "U123"}
    client.files_info.return_value = {
        "file": {
            "id": "F123",
            "name": "orders.parquet",
            "size": 1024,
            "file_access": "visible",
            "is_external": False,
            "url_private_download": "https://files.slack.com/files-pri/T123-F123/download/orders.parquet",
        }
    }
    return client


def _body() -> bytes:
    return json.dumps(
        {
            "type": "event_callback",
            "team_id": "T123",
            "event": {
                "type": "entity_details_requested",
                "user": "U123",
                "external_ref": {"id": "F123", "type": APP_FILE_REF_TYPE},
                "entity_url": "https://viewer.example.com/files/F123",
                "channel": "C123",
                "message_ts": "123.456",
                "trigger_id": "trigger-123",
            },
        }
    ).encode()


def _signed_headers(verifier: SignatureVerifier, body: bytes) -> dict[str, str]:
    timestamp = str(int(time()))
    signature = verifier.generate_signature(timestamp=timestamp, body=body)
    assert signature is not None
    return {"X-Slack-Request-Timestamp": timestamp, "X-Slack-Signature": signature}
