"""The user must understand the demo before any shared post is possible."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import Mock

import pytest
from slack_bolt import App, BoltRequest
from slack_sdk import WebClient
from slack_sdk.web import SlackResponse

import slack_parquet_viewer.demo.message.bolt as demo_bolt
from slack_parquet_viewer.demo.message.bolt import create_demo_app
from slack_parquet_viewer.demo.message.confirm import confirmation_view
from slack_parquet_viewer.demo.message.preview import render_example_preview
from slack_parquet_viewer.demo.message.sample import example_inspection
from slack_parquet_viewer.demo.message.socket import load_socket_tokens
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


def test_confirmed_submission_posts_example_preview_in_selected_thread(demo_slack: Mock) -> None:
    app = _demo_app()

    response = app.dispatch(_submission())

    assert response.status == 200
    file_info, query_result = example_inspection()
    payload = render_example_preview(file_info, query_result)
    demo_slack.assert_called_once_with(
        channel="C_TEST",
        thread_ts="1234567890.123450",
        text=payload["text"],
        blocks=payload["blocks"],
    )


def test_duplicate_submission_posts_once(demo_slack: Mock) -> None:
    app = _demo_app()

    assert app.dispatch(_submission()).status == 200
    assert app.dispatch(_submission()).status == 200

    demo_slack.assert_called_once()


def test_concurrent_duplicate_stays_reserved_past_cache_expiry(demo_slack: Mock, demo_clock: _Clock) -> None:
    app = _demo_app()
    post_started = Event()
    release_post = Event()

    def slow_post(**kwargs: Any) -> dict[str, bool]:
        post_started.set()
        assert release_post.wait(5), "the test must release the pending Slack post"
        return {"ok": True}

    demo_slack.side_effect = slow_post
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(app.dispatch, _submission())
        try:
            assert post_started.wait(5), "the first submission must reach Slack"
            demo_clock.now += demo_bolt._SUBMISSION_TTL_SECONDS
            assert app.dispatch(_submission()).status == 200
            demo_slack.assert_called_once()
        finally:
            release_post.set()
        assert first.result(timeout=5).status == 200

    assert app.dispatch(_submission()).status == 200
    demo_slack.assert_called_once()


def test_failed_post_can_be_retried(demo_slack: Mock) -> None:
    demo_slack.side_effect = [RuntimeError("post failed"), {"ok": True}]
    app = _demo_app()

    assert app.dispatch(_submission()).status == 500
    assert app.dispatch(_submission()).status == 200
    assert app.dispatch(_submission()).status == 200

    assert demo_slack.call_count == 2


@pytest.mark.parametrize("operation", ["example_inspection", "render_example_preview"])
def test_failed_preview_preparation_can_be_retried(
    operation: str, demo_slack: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare = Mock(wraps=getattr(demo_bolt, operation), side_effect=RuntimeError("preparation failed"))
    monkeypatch.setattr(demo_bolt, operation, prepare)
    app = _demo_app()

    assert app.dispatch(_submission()).status == 500
    demo_slack.assert_not_called()
    prepare.side_effect = None
    assert app.dispatch(_submission()).status == 200

    demo_slack.assert_called_once()


def test_successful_submission_is_forgotten_at_expiry(demo_slack: Mock, demo_clock: _Clock) -> None:
    app = _demo_app()
    assert app.dispatch(_submission()).status == 200
    demo_clock.now += demo_bolt._SUBMISSION_TTL_SECONDS - 1
    assert app.dispatch(_submission()).status == 200
    demo_slack.assert_called_once()

    demo_clock.now += 1
    assert app.dispatch(_submission()).status == 200

    assert demo_slack.call_count == 2


def test_successful_submission_cache_is_bounded(demo_slack: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(demo_bolt, "_MAX_SUBMITTED_VIEWS", 2)
    app = _demo_app()
    for view_id in ("V_FIRST", "V_SECOND", "V_THIRD", "V_SECOND", "V_THIRD"):
        assert app.dispatch(_submission(view_id)).status == 200
    assert demo_slack.call_count == 3

    assert app.dispatch(_submission("V_FIRST")).status == 200

    assert demo_slack.call_count == 4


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

    monkeypatch.setattr(WebClient, "auth_test", _auth_test)
    monkeypatch.setattr(WebClient, "views_open", fake_views_open)
    posted = Mock()
    monkeypatch.setattr(WebClient, "chat_postMessage", posted)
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
    posted.assert_not_called()


@pytest.fixture
def demo_slack(monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.delenv("SLACK_CLIENT_ID", raising=False)
    monkeypatch.delenv("SLACK_CLIENT_SECRET", raising=False)
    monkeypatch.setattr(WebClient, "auth_test", _auth_test)
    posted = Mock(return_value={"ok": True})
    monkeypatch.setattr(WebClient, "chat_postMessage", posted)
    return posted


@pytest.fixture
def demo_clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(demo_bolt, "monotonic", clock)
    return clock


def _demo_app() -> App:
    app = create_demo_app("xoxb-test")
    app.listener_runner.process_before_response = True
    return app


def _submission(view_id: str = "V_TEST") -> BoltRequest:
    source = SourceContext(channel_id=SlackChannelId("C_TEST"), message_ts=SlackMessageTs("1234567890.123450"))
    return BoltRequest(
        mode="socket_mode",
        body={
            "type": "view_submission",
            "team": {"id": "T_TEST"},
            "user": {"id": "U_VIEWER"},
            "view": {
                "id": view_id,
                "type": "modal",
                "callback_id": "post_synthetic_preview",
                "private_metadata": source.model_dump_json(),
            },
        },
    )


def _auth_test(client: WebClient, **kwargs: Any) -> SlackResponse:
    return SlackResponse(
        client=client,
        http_verb="POST",
        api_url="https://slack.com/api/auth.test",
        req_args={},
        data={"ok": True, "team_id": "T_TEST", "user_id": "U_BOT", "bot_id": "B_TEST"},
        headers={"x-oauth-scopes": "commands,files:read,chat:write"},
        status_code=200,
    )


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now
