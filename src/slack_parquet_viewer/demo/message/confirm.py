"""Confirmation modal for sharing example data in a conversation thread."""

from slack_sdk.models.blocks import MarkdownTextObject, PlainTextObject, SectionBlock
from slack_sdk.models.views import View as SlackView

from slack_parquet_viewer.ui.context import SlackChannelId, SlackMessageTs, SourceContext


def confirmation_view(channel_id: SlackChannelId, message_ts: SlackMessageTs) -> SlackView:
    """Build the confirmation modal for posting example data to a message thread.

    Args:
        channel_id: Identifier of the conversation containing the selected message.
        message_ts: Original Slack message identifier used as the parent thread reference.

    Returns:
        A Slack modal ready for views_open, with source identifiers in
        private_metadata for the submission handler.

    Raises:
        ValidationError: If either identifier is empty or cannot be validated as a string.
    """
    source = SourceContext(channel_id=channel_id, message_ts=message_ts)
    return SlackView(
        type="modal",
        callback_id="post_synthetic_preview",
        title=PlainTextObject(text="Rowside Demo"),
        submit=PlainTextObject(text="Post Demo"),
        close=PlainTextObject(text="Cancel"),
        private_metadata=source.model_dump_json(),
        blocks=[
            SectionBlock(
                text=MarkdownTextObject(
                    text=(
                        "*Example data only.* This demo does not read the selected file. "
                        "*Post Demo* shares an example table and schema in this message's thread. "
                        "People in this conversation can see it."
                    ),
                ),
            ),
        ],
    )
