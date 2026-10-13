"""Check the signed Slack event to authorized viewer launch chain."""

import asyncio
import json
from time import time
from typing import cast
from unittest.mock import AsyncMock

import pytest
from slack_sdk.signature import SignatureVerifier
from slack_sdk.web.async_client import AsyncWebClient

from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.slack.file_access import APP_FILE_REF_TYPE, SlackFileAccessDenied
from slack_parquet_viewer.slack.file_launch import issue_verified_file_launch
from slack_parquet_viewer.slack.work_object_open import UntrustedSlackRequest


def test_verified_slack_user_receives_one_file_scoped_launch() -> None:
    verifier = SignatureVerifier("test signing secret")
    body = _event_body()
    client = _client()
    sessions = ViewerSessions(b"v" * 32)

    ticket, file = asyncio.run(
        issue_verified_file_launch(
            body,
            _signed_headers(verifier, body),
            verifier=verifier,
            user_client=cast(AsyncWebClient, client),
            sessions=sessions,
        )
    )

    assert file.filename == "orders.parquet"
    assert sessions.authenticate(sessions.exchange(ticket).token) == file.scope
    client.auth_test.assert_awaited_once()
    client.files_info.assert_awaited_once_with(file="F123")


def test_untrusted_click_never_checks_a_file_or_issues_a_launch() -> None:
    verifier = SignatureVerifier("test signing secret")
    body = _event_body()
    client = _client()
    sessions = ViewerSessions(b"v" * 32)
    headers = _signed_headers(verifier, body)

    with pytest.raises(UntrustedSlackRequest):
        asyncio.run(
            issue_verified_file_launch(
                body.replace(b"U123", b"U999"),
                headers,
                verifier=verifier,
                user_client=cast(AsyncWebClient, client),
                sessions=sessions,
            )
        )

    client.auth_test.assert_not_awaited()
    client.files_info.assert_not_awaited()


def test_wrong_user_token_cannot_issue_a_launch() -> None:
    verifier = SignatureVerifier("test signing secret")
    body = _event_body()
    client = _client()
    client.auth_test.return_value = {"team_id": "T123", "user_id": "U999"}
    sessions = ViewerSessions(b"v" * 32)

    with pytest.raises(SlackFileAccessDenied):
        asyncio.run(
            issue_verified_file_launch(
                body,
                _signed_headers(verifier, body),
                verifier=verifier,
                user_client=cast(AsyncWebClient, client),
                sessions=sessions,
            )
        )

    client.files_info.assert_not_awaited()


def _event_body() -> bytes:
    return json.dumps(
        {
            "type": "event_callback",
            "team_id": "T123",
            "event": {
                "type": "entity_details_requested",
                "user": "U123",
                "external_ref": {"id": "F123", "type": APP_FILE_REF_TYPE},
                "channel": "C123",
                "message_ts": "123.456",
                "trigger_id": "trigger-123",
            },
        }
    ).encode("utf-8")


def _signed_headers(verifier: SignatureVerifier, body: bytes) -> dict[str, str]:
    timestamp = str(int(time()))
    signature = verifier.generate_signature(timestamp=timestamp, body=body)
    assert signature is not None
    return {"X-Slack-Request-Timestamp": timestamp, "X-Slack-Signature": signature}


def _client() -> AsyncMock:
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
