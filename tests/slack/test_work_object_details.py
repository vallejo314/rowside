"""Check public Work Object cards and per-viewer embed URLs."""

from urllib.parse import parse_qs, urlsplit

import pytest

from rowside.auth.viewer_sessions import ViewerSessions, launch_reference
from rowside.domain.authorized_file import AuthorizedSlackFile
from rowside.domain.source_reader import ParquetReader
from rowside.domain.viewer_scope import ViewerScope
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.file_access import APP_FILE_REF_TYPE
from rowside.slack.work_object_details import (
    embed_preview_url,
    file_card_metadata,
    file_details_metadata,
    file_entity_url,
)
from tests.factories.work_object import WorkObjectOpenFactory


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
    assert parse_qs(urlsplit(preview).query) == {"ticket": [ticket], "launch": [launch_reference(ticket)]}
    assert ticket not in str(metadata["external_ref"])


@pytest.mark.parametrize(
    "change",
    [{"user_id": "U999"}, {"entity_url": "https://viewer.example.com/files/F999"}],
    ids=["wrong-user", "wrong-url"],
)
def test_details_reject_another_user_or_entity_url(change: dict[str, str]) -> None:
    scope = ViewerScope(team_id="T123", user_id="U123", file_id="F123")
    file = AuthorizedSlackFile(scope=scope, filename="orders.parquet", size_bytes=1024, reader=ParquetReader())
    opened = _opened().model_copy(update=change)
    with pytest.raises(ValueError, match="does not match"):
        file_details_metadata(opened, file, "https://viewer.example.com", "ticket")


@pytest.mark.parametrize(
    "origin",
    [
        "http://viewer.example.com",
        "https://slack.com",
        "https://workspace.slack-mcps.com",
        "https://slack-mcps-host.com",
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
    return WorkObjectOpenFactory.build(entity_id="F123")
