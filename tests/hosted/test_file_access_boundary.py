"""Keep rejected Slack lookups inside the hosted API's error contract."""

import asyncio
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest
from fastapi import FastAPI
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.viewer_scope import ViewerScope
from rowside.hosted.file_source import SlackFilePreparer
from rowside.hosted.query_api import create_hosted_query_router
from rowside.hosted.query_manager import HostedQueryManager, PrivateWorkerClient
from tests.factories.slack_file import SlackFileMetadataFactory
from tests.factories.slack_response import http_error_response


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        ("identity", 403),
        ("file", 415),
        ("url", 415),
        ("unavailable", 503),
        ("reauth", 401),
        ("denied", 403),
        ("invalid_json", 503),
    ],
)
def test_lookup_failures_stop_before_download_or_worker_admission(
    tmp_path: Path, failure: str, status: int, caplog: pytest.LogCaptureFixture
) -> None:
    user = AsyncMock(spec=AsyncWebClient)
    identity: dict[str, object] = {"ok": True, "team_id": "T123", "user_id": "U123"}
    file: dict[str, object] = dict(SlackFileMetadataFactory.build(id="F123"))
    if failure == "identity":
        identity["user_id"] = {"private": "response-sentinel"}
    elif failure == "file":
        file["size"] = {"private": "response-sentinel"}
    elif failure == "url":
        file["url_private_download"] = "https://files.slack.com:response-sentinel/file"
    user.auth_test.return_value = _response(user, identity)
    user.files_info.return_value = _response(user, {"ok": True, "file": file})
    if failure in {"unavailable", "reauth", "denied"}:
        code: object = {"private": "response-sentinel"}
        if failure == "reauth":
            code = "invalid_auth"
        elif failure == "denied":
            code = "file_not_found"
        user.files_info.side_effect = SlackApiError(  # type: ignore[no-untyped-call]
            "response-sentinel", _response(user, {"ok": False, "error": code, "private": "response-sentinel"})
        )

    async def token_for(_team: str, _user: str) -> str:
        return "xoxp-test"

    download = AsyncMock()
    supervisor = Mock(spec=PrivateWorkerClient)
    preparer = SlackFilePreparer(
        tmp_path,
        user_token_for=token_for,
        user_client_factory=lambda _token: cast(AsyncWebClient, user),
        download=download,
    )
    manager = HostedQueryManager(preparer, supervisor)
    sessions = ViewerSessions(b"s" * 32)
    token = sessions.exchange(sessions.issue_launch(ViewerScope(team_id="T123", user_id="U123", file_id="F123"))).token
    app = FastAPI()
    app.include_router(create_hosted_query_router(sessions, manager))

    async def exercise() -> None:
        raw_response = http_error_response(503) if failure == "invalid_json" else None
        if raw_response is not None:
            user.files_info.side_effect = SlackApiError("response-sentinel", raw_response)  # type: ignore[no-untyped-call]
        try:
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.get("/api/viewer/schema", headers={"Authorization": f"Bearer {token}"})
            assert response.status_code == status
            assert "response-sentinel" not in response.text
            assert "response-sentinel" not in caplog.text
            download.assert_not_awaited()
            supervisor.open.assert_not_awaited()
            assert list(tmp_path.iterdir()) == []
            if failure == "identity":
                user.files_info.assert_not_awaited()
        finally:
            await manager.close_all()
            if raw_response is not None:
                raw_response.close()

    asyncio.run(exercise())


def _response(client: AsyncMock, data: dict[str, object]) -> AsyncSlackResponse:
    return AsyncSlackResponse(
        client=client,
        http_verb="POST",
        api_url="https://slack.com/api/test",
        req_args={},
        data=data,
        headers={},
        status_code=200,
    )
