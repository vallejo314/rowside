"""Check that a Work Object file is visible to the invoking Slack user."""

import asyncio
import logging
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientConnectionError, ClientPayloadError, ServerTimeoutError
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from slack_parquet_viewer.domain.source_reader import CsvReader, JsonReader, ParquetReader
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.domain.work_object_open import WorkObjectOpen
from slack_parquet_viewer.slack.file_access import (
    APP_FILE_REF_TYPE,
    SlackFileAccessDenied,
    SlackFileLookupUnavailable,
    SlackUserReauthorizationRequired,
    UnsupportedSlackFile,
    authorize_viewer_file,
    authorize_work_object_file,
)
from slack_parquet_viewer.slack.file_url import private_slack_file_target


def test_matching_user_token_can_open_visible_parquet() -> None:
    client = _client()

    authorized = asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))

    assert authorized.scope.team_id == "T123"
    assert authorized.scope.user_id == "U123"
    assert authorized.scope.file_id == "F123"
    assert authorized.filename == "orders.parquet"
    assert authorized.reader == ParquetReader()
    client.auth_test.assert_awaited_once()
    client.files_info.assert_awaited_once_with(file="F123")


def test_sdk_auth_response_is_accepted_at_the_validation_boundary() -> None:
    client = _client()
    client.auth_test.return_value = AsyncSlackResponse(
        client=client,
        http_verb="POST",
        api_url="https://slack.com/api/auth.test",
        req_args={},
        data={"ok": True, "team_id": "T123", "user_id": "U123"},
        headers={},
        status_code=200,
    )

    authorized = asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))

    assert authorized.scope.user_id == "U123"
    client.files_info.assert_awaited_once_with(file="F123")


def test_viewer_scope_rechecks_access_and_keeps_download_url_on_the_host() -> None:
    client = _client()
    scope = ViewerScope(team_id="T123", user_id="U123", file_id="F123")

    source = asyncio.run(authorize_viewer_file(scope, cast(AsyncWebClient, client)))

    assert source.file.scope == scope
    assert source.private_url == client.files_info.return_value["file"]["url_private_download"]
    assert "files.slack.com" not in repr(source)
    client.auth_test.assert_awaited_once()
    client.files_info.assert_awaited_once_with(file="F123")


def test_viewer_scope_rejects_a_token_for_another_user_before_file_lookup(caplog: pytest.LogCaptureFixture) -> None:
    client = _client()
    client.auth_test.return_value = {"team_id": "T123", "user_id": "U999"}
    scope = ViewerScope(team_id="T123", user_id="U123", file_id="F123")

    with caplog.at_level(logging.WARNING, logger="slack_parquet_viewer.slack.file_access"):
        with pytest.raises(SlackFileAccessDenied):
            asyncio.run(authorize_viewer_file(scope, cast(AsyncWebClient, client)))

    client.files_info.assert_not_awaited()
    assert "viewer_file_access denied reason=identity_mismatch" in caplog.text
    assert "U123" not in caplog.text


def test_successful_files_info_without_file_access_field_is_accepted() -> None:
    client = _client()
    del client.files_info.return_value["file"]["file_access"]

    authorized = asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))

    assert authorized.scope.file_id == "F123"


@pytest.mark.parametrize(
    "identity", [{"team_id": "T123", "user_id": "U999"}, {"team_id": "T123", "user_id": "U123", "bot_id": "B123"}]
)
def test_wrong_user_or_bot_token_cannot_authorize(identity: dict[str, str]) -> None:
    client = _client()
    client.auth_test.return_value = identity

    with pytest.raises(SlackFileAccessDenied):
        asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))

    client.files_info.assert_not_awaited()


def test_invisible_or_wrong_file_is_denied() -> None:
    for change in ({"file_access": "check_file_info"}, {"id": "F999"}):
        client = _client()
        client.files_info.return_value["file"].update(change)
        with pytest.raises(SlackFileAccessDenied):
            asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))


def test_visible_csv_uses_the_csv_reader() -> None:
    client = _client()
    client.files_info.return_value["file"]["name"] = "orders.CSV"

    authorized = asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))

    assert authorized.reader == CsvReader()


@pytest.mark.parametrize(
    ("filename", "reader"),
    [
        ("orders.json", JsonReader()),
        ("orders.jsonl", JsonReader(layout="newline_delimited")),
        ("orders.ndjson", JsonReader(layout="newline_delimited")),
    ],
)
def test_visible_json_uses_the_checked_layout(filename: str, reader: JsonReader) -> None:
    client = _client()
    client.files_info.return_value["file"]["name"] = filename

    authorized = asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))

    assert authorized.reader == reader


def test_oversized_or_unsupported_file_is_rejected() -> None:
    for change in ({"size": 26 * 1024 * 1024}, {"name": "orders.txt"}, {"is_external": True}):
        client = _client()
        client.files_info.return_value["file"].update(change)
        with pytest.raises(UnsupportedSlackFile):
            asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))


@pytest.mark.parametrize(("status", "code"), [(429, "ratelimited"), (200, "internal_error")])
def test_slack_outage_is_not_reported_as_permission_denial(status: int, code: str) -> None:
    client = _client()
    response = Mock(status_code=status)
    response.get.return_value = code
    client.files_info.side_effect = SlackApiError("Slack error", response)  # type: ignore[no-untyped-call]

    with pytest.raises(SlackFileLookupUnavailable):
        asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))


@pytest.mark.parametrize("method", ["auth_test", "files_info"])
@pytest.mark.parametrize("error_type", [ClientConnectionError, ClientPayloadError, ServerTimeoutError, TimeoutError])
def test_slack_transport_errors_are_unavailable(method: str, error_type: type[Exception]) -> None:
    client = _client()
    error = error_type("private transport detail")
    getattr(client, method).side_effect = error

    with pytest.raises(SlackFileLookupUnavailable, match="Could not check Slack file access") as raised:
        asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))

    assert raised.value.__cause__ is error
    assert "private transport detail" not in str(raised.value)
    if method == "auth_test":
        client.files_info.assert_not_awaited()


@pytest.mark.parametrize("method", ["auth_test", "files_info"])
def test_cancellation_during_slack_lookup_propagates(method: str) -> None:
    client = _client()
    getattr(client, method).side_effect = asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))


@pytest.mark.parametrize("code", ["file_not_found", "access_denied", "not_visible", "file_deleted"])
def test_explicit_slack_file_denials_fail_closed(code: str, caplog: pytest.LogCaptureFixture) -> None:
    client = _client()
    response = Mock(status_code=200)
    response.get.return_value = code
    client.files_info.side_effect = SlackApiError("Slack denial", response)  # type: ignore[no-untyped-call]

    with caplog.at_level(logging.WARNING, logger="slack_parquet_viewer.slack.file_access"):
        with pytest.raises(SlackFileAccessDenied):
            asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))
    assert f"viewer_file_access denied reason=slack_api code={code}" in caplog.text
    assert "F123" not in caplog.text


@pytest.mark.parametrize("method", ["auth_test", "files_info"])
@pytest.mark.parametrize("code", ["invalid_auth", "missing_scope", "token_expired", "token_revoked"])
def test_invalid_user_token_requires_reauthorization(method: str, code: str) -> None:
    client = _client()
    response = Mock(status_code=200)
    response.get.return_value = code
    getattr(client, method).side_effect = SlackApiError("User token error", response)  # type: ignore[no-untyped-call]

    with pytest.raises(SlackUserReauthorizationRequired):
        asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))


def test_other_work_object_type_is_rejected_before_slack_call() -> None:
    client = _client()
    opened = _opened().model_copy(update={"entity_type": "document"})

    with pytest.raises(SlackFileAccessDenied):
        asyncio.run(authorize_work_object_file(opened, cast(AsyncWebClient, client)))

    client.auth_test.assert_not_awaited()


def test_private_download_url_cannot_redirect_token_to_another_host() -> None:
    assert private_slack_file_target("https://files.slack.com/files-pri/T123-F123/download/x.parquet") == (
        "/files-pri/T123-F123/download/x.parquet"
    )
    for url in (
        "https://files.slack.com.evil.test/file",
        "https://files.slack.com:444/file",
        "http://files.slack.com/file",
    ):
        with pytest.raises(ValueError):
            private_slack_file_target(url)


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
