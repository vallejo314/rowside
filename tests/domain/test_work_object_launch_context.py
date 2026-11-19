"""Preserve thread and shared-view context when translating a Work Object click."""

import pytest

from rowside.domain.viewer_launch import SlackThread, ViewMessage
from tests.factories.work_object import WorkObjectOpenFactory


@pytest.mark.parametrize(
    ("channel", "message", "parent", "expected", "clicked"),
    [
        (
            "C123",
            "123.456",
            None,
            SlackThread(channel_id="C123", thread_ts="123.456"),
            ViewMessage(channel_id="C123", message_ts="123.456"),
        ),
        (
            "C123",
            "123.456",
            "100.001",
            SlackThread(channel_id="C123", thread_ts="100.001"),
            ViewMessage(channel_id="C123", message_ts="123.456"),
        ),
        (None, "123.456", None, None, None),
        ("C123", None, "100.001", None, None),
    ],
)
def test_launch_context_retains_the_available_thread(
    channel: str | None,
    message: str | None,
    parent: str | None,
    expected: SlackThread | None,
    clicked: ViewMessage | None,
) -> None:
    opened = WorkObjectOpenFactory.build(channel_id=channel, message_ts=message, thread_ts=parent)
    assert opened.launch_context().thread == expected
    assert opened.launch_context().message == clicked
    assert opened.launch_context().shared_view_id is None
    shared_id = "a" * 32
    shared = opened.launch_context(shared_view_id=shared_id)
    assert shared.thread == expected
    assert shared.message == clicked
    assert shared.shared_view_id == shared_id
