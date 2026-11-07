"""Preserve publication uncertainty without exposing Slack response values."""

import asyncio
import traceback
from unittest.mock import AsyncMock

import pytest
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from rowside.domain.saved_view import SavedSource, SavedView, SavedViewDefinition
from rowside.domain.viewer_launch import SlackThread, ViewMessage
from rowside.slack.shared_views import SlackViewPublisher
from rowside.viewer_state.publishing import PublicationError
from tests.factories.slack_response import http_error_response


@pytest.mark.parametrize(
    ("failure", "uncertain"),
    [
        ("definite", False),
        ("unknown", True),
        ("malformed-code", True),
        ("raw-response", True),
        ("invalid-success", True),
        ("transport", True),
    ],
)
def test_publisher_keeps_failure_classification_and_redacts_tracebacks(failure: str, uncertain: bool) -> None:
    async def exercise() -> None:
        client = AsyncMock(spec=AsyncWebClient)
        raw = http_error_response(503) if failure == "raw-response" else None
        if failure == "invalid-success":
            client.chat_postMessage.return_value = {"ok": True, "channel": "C1", "ts": "response-sentinel"}
        elif failure == "transport":
            client.chat_postMessage.side_effect = TimeoutError("response-sentinel")
        else:
            code: object = "channel_not_found" if failure == "definite" else "unknown"
            if failure == "malformed-code":
                code = {"private": "response-sentinel"}
            response = (
                raw
                if raw is not None
                else AsyncSlackResponse(
                    client=client,
                    http_verb="POST",
                    api_url="https://slack.com/api/chat.postMessage",
                    req_args={},
                    data={"ok": False, "error": code, "private": "response-sentinel"},
                    headers={},
                    status_code=200,
                )
            )
            client.chat_postMessage.side_effect = SlackApiError("response-sentinel", response)  # type: ignore[no-untyped-call]
        view = SavedView(
            id="a" * 32,
            name="Orders",
            revision=1,
            kind="shared",
            definition=SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1"),
        )
        try:
            publisher = SlackViewPublisher(client, "https://viewer.example.com")
            with pytest.raises(PublicationError) as raised:
                await publisher.post(view, SlackThread(channel_id="C1", thread_ts="123.456"), "b" * 32)
            assert raised.value.uncertain is uncertain
            assert "response-sentinel" not in "".join(traceback.format_exception(raised.value))
            client.chat_postMessage.assert_awaited_once()
        finally:
            if raw is not None:
                raw.close()

    asyncio.run(exercise())


def test_binary_sdk_success_does_not_confirm_a_reply_update() -> None:
    async def exercise() -> None:
        client = AsyncMock(spec=AsyncWebClient)
        response = AsyncSlackResponse(
            client=client,
            http_verb="POST",
            api_url="https://slack.com/api/chat.update",
            req_args={},
            data=b"response-sentinel",
            headers={},
            status_code=200,
        )
        client.chat_update.return_value = response.validate()  # type: ignore[no-untyped-call]
        view = SavedView(
            id="a" * 32,
            name="Orders",
            revision=1,
            kind="shared",
            definition=SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1"),
        )
        publisher = SlackViewPublisher(client, "https://viewer.example.com")
        with pytest.raises(RuntimeError) as raised:
            await publisher.rename(view, ViewMessage(channel_id="C1", message_ts="123.789"))
        assert "response-sentinel" not in "".join(traceback.format_exception(raised.value))

    asyncio.run(exercise())


@pytest.mark.parametrize("acknowledgement", ["false", 1])
def test_truthy_non_boolean_sdk_acknowledgement_does_not_confirm_a_post(acknowledgement: object) -> None:
    async def exercise() -> None:
        client = AsyncMock(spec=AsyncWebClient)
        response = AsyncSlackResponse(
            client=client,
            http_verb="POST",
            api_url="https://slack.com/api/chat.postMessage",
            req_args={},
            data={"ok": acknowledgement, "channel": "C1", "ts": "123.789"},
            headers={},
            status_code=200,
        )
        client.chat_postMessage.return_value = response.validate()  # type: ignore[no-untyped-call]
        view = SavedView(
            id="a" * 32,
            name="Orders",
            revision=1,
            kind="shared",
            definition=SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT 1"),
        )
        with pytest.raises(PublicationError) as raised:
            await SlackViewPublisher(client, "https://viewer.example.com").post(
                view, SlackThread(channel_id="C1", thread_ts="123.456"), "b" * 32
            )
        assert raised.value.uncertain

    asyncio.run(exercise())
