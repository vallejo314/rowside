"""Check pre-parse request admission for mounted, opaque-origin viewers."""

import asyncio
import json
from typing import cast

import pytest
from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Message, Scope

from slack_parquet_viewer.auth.api import create_viewer_auth_router
from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.domain.query_request import MAX_SQL_CHARACTERS, QueryRowRequest
from slack_parquet_viewer.domain.query_session import QueryRunResult
from slack_parquet_viewer.domain.row_block import RowBlock
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.hosted.query_api import create_hosted_query_router
from slack_parquet_viewer.hosted.query_manager import HostedQueryManager
from slack_parquet_viewer.hosted.request_limits import (
    MAX_SESSION_BODY_BYTES,
    MAX_VIEWER_BODY_BYTES,
    ViewerRequestLimitsMiddleware,
)


@pytest.mark.parametrize("content_length", [None, "1", str(MAX_VIEWER_BODY_BYTES * 2)])
@pytest.mark.parametrize("path", ["/session", "/query/run"])
def test_oversized_stream_stops_before_parsing_or_authentication(path: str, content_length: str | None) -> None:
    app, _sessions, manager = _viewer_app()
    limit = MAX_SESSION_BODY_BYTES if path == "/session" else MAX_VIEWER_BODY_BYTES
    chunks = [b"{" + b"x" * 1023, *([b"x" * 1024] * (limit // 1024 + 2))]
    headers = {"origin": "null"}
    if content_length is not None:
        headers["content-length"] = content_length

    messages, received = asyncio.run(_post(app, path, chunks, headers=headers))

    assert messages[0]["status"] == 413
    assert received == limit // 1024 + 1
    assert received < len(chunks)
    response = b"".join(message.get("body", b"") for message in messages)
    assert len(response) < 200
    assert b"xxxxxxxx" not in response
    response_headers = dict(messages[0]["headers"])
    assert response_headers[b"cache-control"] == b"no-store"
    assert response_headers[b"access-control-allow-origin"] == b"null"
    assert manager.requests == []


def test_ticket_exchange_accepts_exact_budget_and_rejects_one_extra_byte() -> None:
    app, sessions, _manager = _viewer_app()
    ticket = sessions.issue_launch(ViewerScope(team_id="T123", user_id="U123", file_id="F123"))
    body = json.dumps({"ticket": ticket}).encode().ljust(MAX_SESSION_BODY_BYTES, b" ")
    accepted, _ = asyncio.run(_post(app, "/session", [body]))
    rejected, _ = asyncio.run(_post(app, "/session", [body, b" "]))

    assert accepted[0]["status"] == 200
    credentials = json.loads(accepted[1]["body"])
    assert sessions.authenticate(credentials["token"]).user_id == "U123"
    assert rejected[0]["status"] == 413


@pytest.mark.parametrize("escape_unicode", [False, True])
def test_large_unicode_sql_and_filter_payloads_retain_their_values(escape_unicode: bool) -> None:
    app, sessions, manager = _viewer_app()
    scope = ViewerScope(team_id="T123", user_id="U123", file_id="F123")
    credentials = sessions.exchange(sessions.issue_launch(scope))
    prefix, suffix = "SELECT '", "' AS status"
    sql = prefix + "😀" * (MAX_SQL_CHARACTERS - len(prefix) - len(suffix)) + suffix
    value = "😀雪" * 10_000
    payload = {
        "sql": sql,
        "start_row": 0,
        "end_row": 1,
        "filters": {"status": {"kind": "text", "operator": "contains", "value": value}},
    }
    body = json.dumps(payload, ensure_ascii=escape_unicode).encode()
    assert len(body) < MAX_VIEWER_BODY_BYTES
    messages, _ = asyncio.run(
        _post(app, "/query/run", [body], headers={"authorization": f"Bearer {credentials.token}"})
    )

    assert messages[0]["status"] == 200
    assert len(manager.requests) == 1
    assert manager.requests[0] == QueryRowRequest.model_validate(payload)


def test_small_malformed_json_keeps_the_normal_validation_response() -> None:
    app, _sessions, manager = _viewer_app()
    messages, _ = asyncio.run(_post(app, "/query/run", [b"{invalid-json"]))

    assert messages[0]["status"] == 422
    assert manager.requests == []


def _viewer_app() -> tuple[FastAPI, ViewerSessions, "_RecordingManager"]:
    sessions = ViewerSessions(b"s" * 32)
    manager = _RecordingManager()
    viewer = FastAPI()
    viewer.add_middleware(ViewerRequestLimitsMiddleware)
    viewer.add_middleware(
        CORSMiddleware,
        allow_origins=["null"],
        allow_methods=["POST"],
        allow_headers=["Authorization", "Content-Type"],
    )
    viewer.include_router(create_viewer_auth_router(sessions, prefix=""))
    viewer.include_router(create_hosted_query_router(sessions, cast(HostedQueryManager, manager), prefix=""))
    app = FastAPI()
    app.mount("/api/viewer", viewer)
    return app, sessions, manager


async def _post(
    app: ASGIApp, path: str, chunks: list[bytes], *, headers: dict[str, str] | None = None
) -> tuple[list[Message], int]:
    messages: list[Message] = []
    received = 0

    async def receive() -> Message:
        nonlocal received
        if received == len(chunks):
            return {"type": "http.disconnect"}
        chunk = chunks[received]
        received += 1
        return {"type": "http.request", "body": chunk, "more_body": received < len(chunks)}

    async def send(message: Message) -> None:
        messages.append(message)

    full_path = f"/api/viewer{path}"
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": full_path,
        "raw_path": full_path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (name.encode(), value.encode())
            for name, value in {"content-type": "application/json", **(headers or {})}.items()
        ],
        "client": ("127.0.0.1", 1234),
        "server": ("viewer.example.com", 443),
    }
    await app(scope, receive, send)
    return messages, received


class _RecordingManager:
    def __init__(self) -> None:
        self.requests: list[QueryRowRequest] = []

    async def run_query(self, scope: ViewerScope, request: QueryRowRequest) -> QueryRunResult:
        self.requests.append(request)
        return QueryRunResult(result_id="0" * 32, block=RowBlock(columns=(), rows=(), start_row=0, end_of_result=True))
