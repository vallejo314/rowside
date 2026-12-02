"""Check the signed Slack event to authorized viewer launch chain."""

import asyncio
from time import time
from typing import cast
from unittest.mock import AsyncMock

import pytest
from slack_sdk.signature import SignatureVerifier
from slack_sdk.web.async_client import AsyncWebClient

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.slack.file_access import SlackFileAccessDeniedError
from rowside.slack.file_launch import issue_verified_file_launch
from rowside.slack.present_file_details import present_file_details
from rowside.slack.work_object_open import UntrustedSlackRequestError
from tests.factories.slack_file import SlackFileMetadataFactory
from tests.factories.work_object import WorkObjectOpenFactory, work_object_event_body


def test_verified_slack_user_receives_one_file_scoped_launch() -> None:
    verifier = SignatureVerifier("test signing secret")
    body = _event_body()
    client = _client()
    sessions = ViewerSessions(b"v" * 32)

    launch = asyncio.run(
        issue_verified_file_launch(
            body,
            _signed_headers(verifier, body),
            verifier=verifier,
            user_client=cast(AsyncWebClient, client),
            sessions=sessions,
        )
    )

    assert launch.file.filename == "orders.parquet"
    assert sessions.authenticate(sessions.exchange(launch.ticket).token) == launch.file.scope
    client.auth_test.assert_awaited_once()
    client.files_info.assert_awaited_once_with(file="F123")


def test_untrusted_click_never_checks_a_file_or_issues_a_launch() -> None:
    verifier = SignatureVerifier("test signing secret")
    body = _event_body()
    client = _client()
    sessions = ViewerSessions(b"v" * 32)
    headers = _signed_headers(verifier, body)

    with pytest.raises(UntrustedSlackRequestError):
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

    with pytest.raises(SlackFileAccessDeniedError):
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


def test_present_details_puts_ticket_only_in_the_per_click_embed_url() -> None:
    verifier = SignatureVerifier("test signing secret")
    body = _event_body()
    user_client = _client()
    bot_client = AsyncMock(spec=AsyncWebClient)
    sessions = ViewerSessions(b"v" * 32)

    launch = asyncio.run(
        present_file_details(
            body,
            _signed_headers(verifier, body),
            verifier=verifier,
            user_client=cast(AsyncWebClient, user_client),
            bot_client=cast(AsyncWebClient, bot_client),
            sessions=sessions,
            viewer_origin="https://viewer.example.com",
        )
    )

    bot_client.api_call.assert_awaited_once()
    args, kwargs = bot_client.api_call.await_args
    assert args == ("entity.presentDetails",)
    assert kwargs["json"]["trigger_id"] == "trigger-123"
    metadata = kwargs["json"]["metadata"]
    preview_url = metadata["entity_payload"]["attributes"]["full_size_preview"]["preview_url"]
    assert launch.ticket in preview_url
    assert launch.ticket not in metadata["url"]
    assert sessions.authenticate(sessions.exchange(launch.ticket).token) == launch.file.scope


def test_file_denial_never_presents_an_embed() -> None:
    verifier = SignatureVerifier("test signing secret")
    body = _event_body()
    user_client = _client()
    user_client.auth_test.return_value = {"team_id": "T123", "user_id": "U999"}
    bot_client = AsyncMock(spec=AsyncWebClient)

    with pytest.raises(SlackFileAccessDeniedError):
        asyncio.run(
            present_file_details(
                body,
                _signed_headers(verifier, body),
                verifier=verifier,
                user_client=cast(AsyncWebClient, user_client),
                bot_client=cast(AsyncWebClient, bot_client),
                sessions=ViewerSessions(b"v" * 32),
                viewer_origin="https://viewer.example.com",
            )
        )

    bot_client.api_call.assert_not_awaited()


def _event_body() -> bytes:
    return work_object_event_body(WorkObjectOpenFactory.build(entity_id="F123"))


def _signed_headers(verifier: SignatureVerifier, body: bytes) -> dict[str, str]:
    timestamp = str(int(time()))
    signature = verifier.generate_signature(timestamp=timestamp, body=body)
    assert signature is not None
    return {"X-Slack-Request-Timestamp": timestamp, "X-Slack-Signature": signature}


def _client() -> AsyncMock:
    client = AsyncMock(spec=AsyncWebClient)
    client.auth_test.return_value = {"team_id": "T123", "user_id": "U123"}
    client.files_info.return_value = {"file": SlackFileMetadataFactory.build(id="F123")}
    return client
