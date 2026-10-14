"""Check that hosted OAuth and viewer sessions use the same user's Slack grant."""

import json
from pathlib import Path
from threading import Event
from time import time
from typing import Any, cast
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from pydantic import SecretBytes, SecretStr
from slack_sdk.signature import SignatureVerifier
from slack_sdk.web.async_client import AsyncWebClient

from slack_parquet_viewer.hosted.app import create_hosted_app
from slack_parquet_viewer.hosted.config import HostedPilotConfig
from slack_parquet_viewer.slack.file_access import APP_FILE_REF_TYPE


def test_oauth_click_and_ticket_exchange_share_one_user_scope(tmp_path: Path) -> None:
    config = HostedPilotConfig(
        team_id="T123",
        bot_token=SecretStr("xoxb-test"),
        signing_secret=SecretStr("test signing secret"),
        client_id="test-client-id",
        client_secret=SecretStr("test-client-secret"),
        viewer_origin="https://viewer.example.com",
        viewer_signing_key=SecretBytes(b"v" * 32),
        oauth_database=tmp_path / "oauth.sqlite3",
    )
    oauth = AsyncMock(spec=AsyncWebClient)
    oauth.oauth_v2_access.return_value = {
        "ok": True,
        "app_id": "A123",
        "team": {"id": "T123"},
        "authed_user": {"id": "U123", "scope": "files:read", "access_token": "xoxp-test", "token_type": "user"},
    }
    bot = AsyncMock(spec=AsyncWebClient)
    presented = Event()

    async def record_details(_method: str, **_kwargs: Any) -> dict[str, bool]:
        presented.set()
        return {"ok": True}

    bot.api_call.side_effect = record_details
    user = AsyncMock(spec=AsyncWebClient)
    user.auth_test.return_value = {"team_id": "T123", "user_id": "U123"}
    user.files_info.return_value = {
        "file": {
            "id": "F123",
            "name": "orders.parquet",
            "size": 1024,
            "file_access": "visible",
            "is_external": False,
            "url_private_download": "https://files.slack.com/files-pri/T123-F123/download/orders.parquet",
        }
    }

    def user_client_for(token: str) -> AsyncWebClient:
        assert token == "xoxp-test"
        return cast(AsyncWebClient, user)

    app = create_hosted_app(
        config,
        oauth_client=cast(AsyncWebClient, oauth),
        bot_client=cast(AsyncWebClient, bot),
        user_client_factory=user_client_for,
    )
    verifier = SignatureVerifier("test signing secret")
    click = _work_object_event()
    headers = _signed_headers(verifier, click)

    with TestClient(app, base_url="https://viewer.example.com") as client:
        before_auth = client.post("/slack/events", content=click, headers=headers)
        assert before_auth.status_code == 200
        assert presented.wait(2)
        auth_prompt = bot.api_call.await_args.kwargs["json"]
        assert auth_prompt["user_auth_required"] is True
        assert auth_prompt["user_auth_url"] == "https://viewer.example.com/slack/install?team=T123"
        user.auth_test.assert_not_awaited()

        presented.clear()
        bot.api_call.reset_mock()
        start = client.get(urlsplit(auth_prompt["user_auth_url"]).path + "?team=T123", follow_redirects=False)
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        callback = client.get(
            "/slack/oauth_redirect", params={"state": state, "code": "oauth-code"}, follow_redirects=False
        )
        assert callback.status_code == 303

        after_auth = client.post("/slack/events", content=click, headers=headers)
        assert after_auth.status_code == 200
        assert presented.wait(2)
        details = bot.api_call.await_args.kwargs["json"]
        preview_url = details["metadata"]["entity_payload"]["attributes"]["full_size_preview"]["preview_url"]
        ticket = parse_qs(urlsplit(preview_url).query)["ticket"][0]
        exchange = client.post("/api/viewer/session", json={"ticket": ticket})
        assert exchange.status_code == 200
        token = exchange.json()["token"]
        scope = client.get("/api/viewer/session", headers={"Authorization": f"Bearer {token}"})
        replay = client.post("/api/viewer/session", json={"ticket": ticket})

    assert scope.json() == {"team_id": "T123", "user_id": "U123", "file_id": "F123"}
    assert replay.status_code == 401
    user.auth_test.assert_awaited_once()
    user.files_info.assert_awaited_once_with(file="F123")
    assert "test-client-secret" not in repr(config)
    assert "xoxb-test" not in repr(config)


def _work_object_event() -> bytes:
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
