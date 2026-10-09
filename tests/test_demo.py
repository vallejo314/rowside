"""The user must understand the demo before any shared post is possible."""

from slack_parquet_viewer.demo.confirm import confirmation_view
from slack_parquet_viewer.demo.preview import render_example_preview
from slack_parquet_viewer.demo.sample import example_inspection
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
