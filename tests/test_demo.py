"""The user must understand the demo before any shared post is possible."""

from pathlib import Path
from threading import Event
from typing import Any

import pytest
from slack_bolt import BoltRequest
from slack_sdk import WebClient
from slack_sdk.web import SlackResponse

from slack_parquet_viewer.demo.bolt import create_demo_app
from slack_parquet_viewer.demo.confirm import confirmation_view
from slack_parquet_viewer.demo.preview import render_example_preview
from slack_parquet_viewer.demo.sample import example_inspection
from slack_parquet_viewer.demo.socket import load_socket_tokens
from slack_parquet_viewer.ui.context import SlackChannelId, SlackMessageTs, SourceContext


def test_confirmation_explains_example_data_shared_post() -> None:
    channel_id = SlackChannelId("C123456")
    message_ts = SlackMessageTs("1234567890.123450")
    view = confirmation_view(channel_id, message_ts)
    payload = view.to_dict()
    assert payload["type"] == "modal"
    assert payload["callback_id"] == "post_synthetic_preview"
    assert payload["submit"] == {"type": "plain_text", "text": "Post demo"}
    source = SourceContext.model_validate_json(payload["private_metadata"])
    assert source.channel_id == channel_id
    assert source.message_ts == message_ts
    blocks = payload["blocks"]
    description = blocks[0]["text"]["text"]
    assert "Example data only" in description
    assert "does not read the selected file" in description
    assert "People in this conversation can see it" in description


def test_example_preview_labels_its_source() -> None:
    file_info, query_result = example_inspection()
    payload = render_example_preview(file_info, query_result)
    assert "Example data" in str(payload["text"])
    assert "does not read the selected Slack file" in str(payload["text"])
    assert "does not read the selected Slack file" in str(payload["blocks"])


def test_socket_shortcut_uses_bot_auth_when_dotenv_contains_oauth_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_CLIENT_ID", "SLACK_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "SLACK_BOT_TOKEN=xoxb-test\nSLACK_APP_TOKEN=xapp-test\n"
        "SLACK_CLIENT_ID=unused-client-id\nSLACK_CLIENT_SECRET=unused-client-secret\n",
        encoding="utf-8",
    )
    view_opened = Event()

    def fake_auth_test(client: WebClient, **kwargs: Any) -> SlackResponse:
        return SlackResponse(
            client=client,
            http_verb="POST",
            api_url="https://slack.com/api/auth.test",
            req_args={},
            data={"ok": True, "team_id": "T_TEST", "user_id": "U_BOT", "bot_id": "B_TEST"},
            headers={"x-oauth-scopes": "commands,files:read,chat:write"},
            status_code=200,
        )

    def fake_views_open(client: WebClient, **kwargs: Any) -> SlackResponse:
        view_opened.set()
        return SlackResponse(
            client=client,
            http_verb="POST",
            api_url="https://slack.com/api/views.open",
            req_args={},
            data={"ok": True},
            headers={},
            status_code=200,
        )

    monkeypatch.setattr(WebClient, "auth_test", fake_auth_test)
    monkeypatch.setattr(WebClient, "views_open", fake_views_open)
    bot_token, app_token = load_socket_tokens()
    assert (bot_token, app_token) == ("xoxb-test", "xapp-test")
    app = create_demo_app(bot_token)
    response = app.dispatch(
        BoltRequest(
            mode="socket_mode",
            body={
                "type": "message_action",
                "callback_id": "preview_parquet",
                "trigger_id": "test-trigger",
                "team": {"id": "T_TEST"},
                "user": {"id": "U_VIEWER"},
                "channel": {"id": "C_TEST"},
                "message": {"ts": "1234567890.123450"},
            },
        )
    )
    assert response.status == 200
    assert view_opened.wait(1), "the shortcut must reach its handler without an OAuth installation record"
