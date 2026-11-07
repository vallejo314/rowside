"""Check that a Work Object file is visible to the invoking Slack user."""

import asyncio
import logging
import traceback
from typing import cast
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientConnectionError, ClientPayloadError, ClientResponse, ClientSession, ServerTimeoutError
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from rowside.domain.source_reader import CsvReader, JsonReader, ParquetReader
from rowside.domain.viewer_scope import ViewerScope
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.file_access import (
    SlackFileAccessDenied,
    SlackFileLookupUnavailable,
    SlackUserReauthorizationRequired,
    UnsupportedSlackFile,
    authorize_viewer_file,
    authorize_work_object_file,
)
from rowside.slack.file_url import private_slack_file_target
from tests.factories.slack_file import SlackFileMetadataFactory
from tests.factories.slack_response import http_body_response, http_error_response
from tests.factories.work_object import WorkObjectOpenFactory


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

    with caplog.at_level(logging.WARNING, logger="rowside.slack.file_access"):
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
    response = _response(client, {"ok": False, "error": code}, status=status)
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

    assert "private transport detail" not in "".join(traceback.format_exception(raised.value))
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
    response = _response(client, {"ok": False, "error": code})
    client.files_info.side_effect = SlackApiError("Slack denial", response)  # type: ignore[no-untyped-call]

    with caplog.at_level(logging.WARNING, logger="rowside.slack.file_access"):
        with pytest.raises(SlackFileAccessDenied):
            asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))
    assert f"viewer_file_access denied reason=slack_api code={code}" in caplog.text
    assert "F123" not in caplog.text


@pytest.mark.parametrize("method", ["auth_test", "files_info"])
@pytest.mark.parametrize("code", ["invalid_auth", "missing_scope", "token_expired", "token_revoked"])
def test_invalid_user_token_requires_reauthorization(method: str, code: str) -> None:
    client = _client()
    response = _response(client, {"ok": False, "error": code})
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


@pytest.mark.parametrize("method", ["auth_test", "files_info"])
@pytest.mark.parametrize("code", [{"private": "response-sentinel"}, ["response-sentinel"]])
@pytest.mark.parametrize("status", [200, 403])
def test_malformed_error_codes_keep_status_semantics_without_reflection(
    method: str, code: object, status: int, caplog: pytest.LogCaptureFixture
) -> None:
    client = _client()
    response = _response(client, {"ok": False, "error": code}, status=status)
    getattr(client, method).side_effect = SlackApiError("response-sentinel", response)  # type: ignore[no-untyped-call]
    expected = SlackFileAccessDenied if status == 403 else SlackFileLookupUnavailable
    with pytest.raises(expected) as raised:
        asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))
    assert "response-sentinel" not in "".join(traceback.format_exception(raised.value))
    assert "response-sentinel" not in caplog.text
    if method == "auth_test":
        client.files_info.assert_not_awaited()


@pytest.mark.parametrize("method", ["auth_test", "files_info"])
@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("invalid_auth", SlackUserReauthorizationRequired),
        ("file_not_found", SlackFileAccessDenied),
        ("unknown", SlackFileLookupUnavailable),
    ],
)
def test_sdk_errors_do_not_expose_response_data_in_tracebacks(
    method: str, code: str, expected: type[Exception]
) -> None:
    client = _client()
    response = _response(client, {"ok": False, "error": code, "private": "response-sentinel"})
    getattr(client, method).side_effect = SlackApiError("Slack failed", response)  # type: ignore[no-untyped-call]
    with pytest.raises(expected) as raised:
        asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))
    assert "response-sentinel" not in "".join(traceback.format_exception(raised.value))


@pytest.mark.parametrize("stage", ["identity", "file", "url"])
def test_rejected_metadata_does_not_escape_in_tracebacks(stage: str) -> None:
    client = _client()
    if stage == "identity":
        client.auth_test.return_value["user_id"] = {"private": "response-sentinel"}
    elif stage == "file":
        client.files_info.return_value["file"]["size"] = {"private": "response-sentinel"}
    else:
        client.files_info.return_value["file"]["url_private_download"] = (
            "https://files.slack.com:response-sentinel/file"
        )
    with pytest.raises(SlackFileAccessDenied if stage == "identity" else UnsupportedSlackFile) as raised:
        asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))
    assert "response-sentinel" not in "".join(traceback.format_exception(raised.value))
    if stage == "identity":
        client.files_info.assert_not_awaited()


@pytest.mark.parametrize("method", ["auth_test", "files_info"])
def test_binary_sdk_success_is_rejected_as_invalid_metadata(method: str) -> None:
    client = _client()
    response = _response(client, b"response-sentinel")
    getattr(client, method).return_value = response.validate()  # type: ignore[no-untyped-call]
    expected = SlackFileAccessDenied if method == "auth_test" else UnsupportedSlackFile
    with pytest.raises(expected) as raised:
        asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))
    assert "response-sentinel" not in "".join(traceback.format_exception(raised.value))


@pytest.mark.parametrize("method", ["auth_test", "files_info"])
def test_binary_sdk_failure_is_a_lookup_failure(method: str) -> None:
    client = _client()
    response = _response(client, b"response-sentinel", status=503)
    getattr(client, method).side_effect = lambda **_kwargs: response.validate()  # type: ignore[no-untyped-call]
    with pytest.raises(SlackFileLookupUnavailable):
        asyncio.run(authorize_work_object_file(_opened(), cast(AsyncWebClient, client)))
    if method == "auth_test":
        client.files_info.assert_not_awaited()


def test_invalid_port_details_do_not_escape_url_validation() -> None:
    url = "https://files.slack.com:response-sentinel/file"
    with pytest.raises(ValueError) as raised:
        private_slack_file_target(url)
    assert "response-sentinel" not in "".join(traceback.format_exception(raised.value))


@pytest.mark.parametrize("method", ["auth_test", "files_info"])
@pytest.mark.parametrize("status", [200, 403, 503])
def test_raw_http_response_from_sdk_json_failure_keeps_domain_error(method: str, status: int) -> None:
    async def exercise() -> None:
        client = _client()
        response = http_error_response(status)
        getattr(client, method).side_effect = SlackApiError("response-sentinel", response)  # type: ignore[no-untyped-call]
        try:
            with pytest.raises(SlackFileAccessDenied if status == 403 else SlackFileLookupUnavailable) as raised:
                await authorize_work_object_file(_opened(), cast(AsyncWebClient, client))
            assert "response-sentinel" not in "".join(traceback.format_exception(raised.value))
            if method == "auth_test":
                client.files_info.assert_not_awaited()
        finally:
            response.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("method", ["auth_test", "files_info"])
@pytest.mark.parametrize("status", [200, 403, 503])
@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("application/json", b'["response-sentinel"]'),
        ("application/json", b'"response-sentinel"'),
        ("text/plain; charset=utf-8", b"response-sentinel"),
    ],
    ids=["json-array", "json-string", "plain-text"],
)
def test_real_sdk_non_object_responses_keep_domain_errors(
    monkeypatch: pytest.MonkeyPatch, method: str, status: int, content_type: str, body: bytes
) -> None:
    async def exercise() -> None:
        requests: list[str] = []
        responses: list[ClientResponse] = []

        def request(_session: ClientSession, _verb: str, url: str, **_kwargs: object) -> ClientResponse:
            operation = url.rsplit("/", 1)[-1]
            requests.append(operation)
            if operation == "auth.test" and method == "files_info":
                response = http_body_response(
                    200, b'{"ok":true,"team_id":"T123","user_id":"U123"}', content_type="application/json"
                )
            else:
                response = http_body_response(status, body, content_type=content_type)
            responses.append(response)
            return response

        monkeypatch.setattr(ClientSession, "request", request)
        client = AsyncWebClient(token="xoxp-test", retry_handlers=[])
        try:
            with pytest.raises(SlackFileAccessDenied if status == 403 else SlackFileLookupUnavailable) as raised:
                await authorize_work_object_file(_opened(), client)
            assert "response-sentinel" not in "".join(traceback.format_exception(raised.value))
            assert requests == (["auth.test"] if method == "auth_test" else ["auth.test", "files.info"])
        finally:
            for response in responses:
                response.close()

    asyncio.run(exercise())


def _response(client: AsyncMock, data: dict[str, object] | bytes, *, status: int = 200) -> AsyncSlackResponse:
    return AsyncSlackResponse(
        client=client,
        http_verb="POST",
        api_url="https://slack.com/api/test",
        req_args={},
        data=data,
        headers={},
        status_code=status,
    )


def _client() -> AsyncMock:
    client = AsyncMock(spec=AsyncWebClient)
    client.auth_test.return_value = {"team_id": "T123", "user_id": "U123"}
    client.files_info.return_value = {"file": SlackFileMetadataFactory.build(id="F123")}
    return client


def _opened() -> WorkObjectOpen:
    return WorkObjectOpenFactory.build(entity_id="F123")
