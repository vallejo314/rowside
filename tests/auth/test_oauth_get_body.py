"""Keep query-based OAuth GET routes from buffering irrelevant request bodies."""

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from slack_bolt.oauth.async_oauth_flow import AsyncOAuthFlow
from slack_bolt.response import BoltResponse
from starlette.types import Message, Scope

from slack_parquet_viewer.auth.bolt_oauth import BoltUserOAuth
from slack_parquet_viewer.auth.slack_oauth_api import create_slack_oauth_router


@pytest.mark.parametrize("path", ["/slack/install", "/slack/oauth_redirect"])
def test_oauth_get_routes_do_not_consume_body(path: str) -> None:
    asyncio.run(_exercise_oauth_get(path))


async def _exercise_oauth_get(path: str) -> None:
    handler = AsyncMock(return_value=BoltResponse(status=200, body="ok"))
    flow = SimpleNamespace(
        install_path="/slack/install",
        redirect_uri_path="/slack/oauth_redirect",
        handle_installation=handler,
        handle_callback=handler,
    )
    oauth = BoltUserOAuth(cast(AsyncOAuthFlow, flow), "https://viewer.example.com")
    app = FastAPI()
    app.include_router(create_slack_oauth_router(oauth))
    sent: list[Message] = []
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"team=T123&state=synthetic&code=synthetic",
        "root_path": "",
        "headers": [(b"content-type", b"application/json"), (b"cookie", b"synthetic=1")],
        "client": ("127.0.0.1", 1234),
        "server": ("viewer.example.com", 443),
    }

    async def receive() -> Message:
        pytest.fail("OAuth GET must use query parameters and cookies without buffering a body")

    async def send(message: Message) -> None:
        sent.append(message)

    await app(scope, receive, send)
    assert next(message["status"] for message in sent if message["type"] == "http.response.start") == 200
    assert handler.await_args is not None
    request = handler.await_args.args[0]
    assert request.body == {}
    assert request.query["team"] == ["T123"]
