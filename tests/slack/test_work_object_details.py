"""Check public Work Object cards and per-viewer embed URLs."""

from urllib.parse import parse_qs, urlsplit

import pytest

from slack_parquet_viewer.auth.viewer_sessions import ViewerSessions
from slack_parquet_viewer.domain.authorized_file import AuthorizedSlackFile
from slack_parquet_viewer.domain.source_reader import ParquetReader
from slack_parquet_viewer.domain.viewer_scope import ViewerScope
from slack_parquet_viewer.domain.work_object_open import WorkObjectOpen
from slack_parquet_viewer.slack.file_access import APP_FILE_REF_TYPE
from slack_parquet_viewer.slack.work_object_details import (
    embed_preview_url,
    file_card_metadata,
    file_details_metadata,
    file_entity_url,
)


def test_public_card_declares_embed_without_a_launch_ticket() -> None:
    metadata = file_card_metadata("https://viewer.example.com", "F123", "orders.parquet")

    entity = metadata["entities"][0]
    assert entity["url"] == "https://viewer.example.com/files/F123"
    assert entity["external_ref"] == {"id": "F123", "type": APP_FILE_REF_TYPE}
    assert entity["entity_payload"]["attributes"]["full_size_preview"] == {
        "is_supported": True,
        "mime_type": "application/vnd.slack-embed",
    }
    assert "ticket" not in str(metadata)


def test_details_bind_authorized_file_to_clicked_card_and_ticket() -> None:
    scope = ViewerScope(team_id="T123", user_id="U123", file_id="F123")
    file = AuthorizedSlackFile(scope=scope, filename="orders.parquet", size_bytes=1024, reader=ParquetReader())
    opened = _opened()
    ticket = ViewerSessions(b"v" * 32).issue_launch(scope)

    metadata = file_details_metadata(opened, file, "https://viewer.example.com", ticket)

    assert metadata["url"] == opened.entity_url
    preview = metadata["entity_payload"]["attributes"]["full_size_preview"]["preview_url"]
    assert urlsplit(preview).path == "/embed/viewer"
    assert parse_qs(urlsplit(preview).query) == {"ticket": [ticket]}
    assert ticket not in str(metadata["external_ref"])


def test_details_reject_another_user_or_entity_url() -> None:
    scope = ViewerScope(team_id="T123", user_id="U123", file_id="F123")
    file = AuthorizedSlackFile(scope=scope, filename="orders.parquet", size_bytes=1024, reader=ParquetReader())
    for opened in (
        _opened().model_copy(update={"user_id": "U999"}),
        _opened().model_copy(update={"entity_url": "https://viewer.example.com/files/F999"}),
    ):
        with pytest.raises(ValueError, match="does not match"):
            file_details_metadata(opened, file, "https://viewer.example.com", "ticket")


@pytest.mark.parametrize(
    "origin",
    [
        "http://viewer.example.com",
        "https://slack.com",
        "https://viewer.example.com/other",
        "https://user@viewer.example.com",
    ],
)
def test_embed_urls_require_a_plain_non_slack_https_origin(origin: str) -> None:
    with pytest.raises(ValueError, match="HTTPS origin"):
        file_entity_url(origin, "F123")
    with pytest.raises(ValueError, match="HTTPS origin"):
        embed_preview_url(origin, "ticket")


def _opened() -> WorkObjectOpen:
    return WorkObjectOpen(
        team_id="T123",
        user_id="U123",
        entity_id="F123",
        entity_type=APP_FILE_REF_TYPE,
        entity_url="https://viewer.example.com/files/F123",
        channel_id="C123",
        message_ts="123.456",
        trigger_id="trigger-123",
    )
