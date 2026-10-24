"""Check generated Slack file IDs and matching download URLs."""

from tests.factories.slack_file import SlackFileMetadataFactory


def test_slack_file_metadata_factory_sequences_ids_and_uses_overrides() -> None:
    first = SlackFileMetadataFactory.build()
    named = SlackFileMetadataFactory.build(id="F123", name="orders.csv")
    second = SlackFileMetadataFactory.build()

    assert int(second["id"][1:]) == int(first["id"][1:]) + 1
    assert first["url_private_download"].endswith(f"/{first['name']}")
    assert f"T123-{first['id']}" in first["url_private_download"]
    assert named["url_private_download"].endswith("/T123-F123/download/orders.csv")
