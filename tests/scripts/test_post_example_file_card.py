"""Check one-command synthetic uploads and Work Object card replies."""

import json
import sys
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest

from scripts import post_example_file_card


def test_csv_dry_run_generates_a_file_without_contacting_slack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _configure(tmp_path, monkeypatch, "C123", "--format", "csv", "--dry-run")
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: pytest.fail("Slack should not be called"))

    post_example_file_card.main()

    assert (tmp_path / "data" / "example-orders.csv").is_file()
    assert "example-orders.csv" in capsys.readouterr().out
    assert not post_example_file_card.CARD_RECORD.exists()


def test_invalid_public_origin_stops_before_slack_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(tmp_path, monkeypatch, "C123", "--format", "csv")
    monkeypatch.setenv("ROWSIDE_PUBLIC_ORIGIN", "http://viewer.example.com")
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: pytest.fail("Slack should not be called"))

    with pytest.raises(ValueError, match="HTTPS"):
        post_example_file_card.main()

    assert not post_example_file_card.CARD_RECORD.exists()


@pytest.mark.parametrize("file_format", ["parquet", "csv", "json", "xlsx"])
def test_upload_creates_a_new_post_then_replies_with_its_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, file_format: str
) -> None:
    _configure(tmp_path, monkeypatch, "C123", "--format", file_format)
    client = Mock()
    client.files_upload_v2.return_value = {"file": {"id": "F123", "shares": {"public": {"C123": [{"ts": "100.000"}]}}}}
    client.chat_postMessage.return_value = {"ts": "100.001"}
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: client)

    post_example_file_card.main()

    upload = client.files_upload_v2.call_args.kwargs
    reply = client.chat_postMessage.call_args.kwargs
    assert upload["channel"] == "C123"
    assert upload["filename"] == ("example-workbook.xlsx" if file_format == "xlsx" else f"example-orders.{file_format}")
    assert Path(upload["file"]).is_file()
    assert reply["thread_ts"] == "100.000"
    assert reply["metadata"]["entities"][0]["external_ref"] == {"id": "F123", "type": "slack-file"}
    assert reply["metadata"]["entities"][0]["entity_payload"]["attributes"]["title"]["text"] == upload["filename"]
    assert client.files_info.call_count == 0
    assert _record(post_example_file_card.CARD_RECORD) == {
        "state": "posted",
        "file_id": "F123",
        "channel_id": "C123",
        "file_format": file_format,
        "previous_message_timestamps": [],
        "thread_ts": "100.000",
        "message_ts": "100.001",
    }
    assert _record(tmp_path / ".tools" / "rowside" / f"example-{file_format}-upload.json")["file_id"] == "F123"


def test_repeat_uses_the_recorded_channel_and_posts_a_new_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(tmp_path, monkeypatch, "C123")
    client = Mock()
    client.files_upload_v2.side_effect = [
        {"file": {"id": "F123", "shares": {"public": {"C123": [{"ts": "100.000"}]}}}},
        {"file": {"id": "F456", "shares": {"public": {"C123": [{"ts": "200.000"}]}}}},
    ]
    client.chat_postMessage.side_effect = [{"ts": "100.001"}, {"ts": "200.001"}]
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: client)

    post_example_file_card.main()
    monkeypatch.setattr(sys, "argv", ["post_example_file_card"])
    post_example_file_card.main()

    assert client.files_upload_v2.call_count == 2
    assert client.chat_postMessage.call_args.kwargs["thread_ts"] == "200.000"
    assert _record(post_example_file_card.CARD_RECORD)["previous_message_timestamps"] == ["100.001"]
    assert _record(tmp_path / ".tools" / "rowside" / "example-parquet-upload.json")["previous_file_ids"] == ["F123"]


def test_upload_falls_back_to_files_info_for_the_parent_post(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(tmp_path, monkeypatch, "C123", "--format", "csv")
    client = Mock()
    client.files_upload_v2.return_value = {"file": {"id": "F123"}}
    client.files_info.return_value = {"file": {"id": "F123", "shares": {"public": {"C123": [{"ts": "100.000"}]}}}}
    client.chat_postMessage.return_value = {"ts": "100.001"}
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: client)

    post_example_file_card.main()

    client.files_info.assert_called_once_with(file="F123")
    assert client.chat_postMessage.call_args.kwargs["thread_ts"] == "100.000"


def test_new_file_share_can_appear_on_a_later_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(tmp_path, monkeypatch, "C123", "--format", "csv")
    monkeypatch.setattr(post_example_file_card, "_SHARE_RETRY_DELAYS", (0.0, 0.0))
    client = Mock()
    client.files_upload_v2.return_value = {"file": {"id": "F123"}}
    client.files_info.side_effect = [
        {"file": {"id": "F123", "shares": {}}},
        {"file": {"id": "F123", "shares": {"public": {"C123": [{"ts": "100.000"}]}}}},
    ]
    client.chat_postMessage.return_value = {"ts": "100.001"}
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: client)

    post_example_file_card.main()

    assert client.files_info.call_count == 2
    assert client.chat_postMessage.call_args.kwargs["thread_ts"] == "100.000"


def test_missing_file_share_never_posts_a_top_level_card(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(tmp_path, monkeypatch, "C123", "--format", "csv")
    client = Mock()
    client.files_upload_v2.return_value = {"file": {"id": "F123"}}
    client.files_info.return_value = {"file": {"id": "F123"}}
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: client)

    with pytest.raises(RuntimeError, match="no post timestamp"):
        post_example_file_card.main()

    client.chat_postMessage.assert_not_called()
    assert _record(post_example_file_card.CARD_RECORD)["state"] == "uploaded"
    assert _record(tmp_path / ".tools" / "rowside" / "example-csv-upload.json")["file_id"] == "F123"


def test_profile_does_not_reuse_the_old_apps_recorded_channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(tmp_path, monkeypatch, "--env-file", "new.env", "--dry-run")
    profile = tmp_path / "new.env"
    profile.write_text("ROWSIDE_POST_RECORD_DIRECTORY=.tools/new-app\n", encoding="utf-8")
    old_record = tmp_path / ".tools/rowside/example-file-card.json"
    old_record.parent.mkdir(parents=True)
    old_record.write_text(json.dumps({"channel_id": "COLD"}), encoding="utf-8")
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: pytest.fail("Slack should not be called"))

    with pytest.raises(ValueError, match="Pass a Slack channel"):
        post_example_file_card.main()

    assert _record(old_record) == {"channel_id": "COLD"}


def test_upload_uses_only_the_selected_profiles_token_and_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(tmp_path, monkeypatch, "C123", "--env-file", "new.env", "--format", "csv")
    (tmp_path / "new.env").write_text(
        "SLACK_BOT_TOKEN=xoxb-new\nROWSIDE_PUBLIC_ORIGIN=https://new.example.com\n"
        "ROWSIDE_POST_RECORD_DIRECTORY=.tools/new-app\n",
        encoding="utf-8",
    )
    client = Mock()
    client.files_upload_v2.return_value = {"file": {"id": "F123", "shares": {"public": {"C123": [{"ts": "100.000"}]}}}}
    client.chat_postMessage.return_value = {"ts": "100.001"}
    tokens: list[str] = []

    def make_client(token: str) -> Mock:
        tokens.append(token)
        return client

    monkeypatch.setattr(post_example_file_card, "WebClient", make_client)

    post_example_file_card.main()

    assert tokens == ["xoxb-new"]
    assert (tmp_path / ".tools/new-app/example-csv-upload.json").is_file()
    assert (tmp_path / ".tools/new-app/example-file-card.json").is_file()
    assert not (tmp_path / ".tools/rowside/example-file-card.json").exists()


def _configure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *arguments: str) -> None:
    monkeypatch.setattr(post_example_file_card, "ROOT", tmp_path)
    monkeypatch.delenv("ROWSIDE_POST_RECORD_DIRECTORY", raising=False)
    monkeypatch.setattr(
        post_example_file_card, "CARD_RECORD", tmp_path / ".tools" / "rowside" / "example-file-card.json"
    )
    monkeypatch.setattr(post_example_file_card, "_SHARE_RETRY_DELAYS", (0.0,))
    monkeypatch.setattr(sys, "argv", ["post_example_file_card", *arguments])
    monkeypatch.setenv("ROWSIDE_PUBLIC_ORIGIN", "https://viewer.example.com")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")


def _record(path: Path) -> dict[str, object]:
    return cast(dict[str, object], json.loads(path.read_text(encoding="utf-8")))
