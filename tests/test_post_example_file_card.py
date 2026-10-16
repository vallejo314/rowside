"""Check repeatable synthetic Work Object card posting."""

import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import post_example_file_card


def test_dry_run_builds_a_public_card_without_contacting_slack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _configure(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["post_example_file_card", "--dry-run"])
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: pytest.fail("Slack should not be called"))

    post_example_file_card.main()

    metadata = json.loads(capsys.readouterr().out)
    entity = metadata["entities"][0]
    assert entity["url"] == "https://viewer.example.com/files/F123"
    assert "ticket" not in str(metadata)
    assert not post_example_file_card.CARD_RECORD.exists()


def test_post_uses_the_file_thread_and_records_one_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["post_example_file_card"])
    client = Mock()
    client.files_info.return_value = {"file": {"id": "F123", "shares": {"public": {"C123": [{"ts": "123.456"}]}}}}
    client.chat_postMessage.side_effect = [{"ts": "123.789"}, {"ts": "124.000"}]
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: client)

    post_example_file_card.main()

    arguments = client.chat_postMessage.call_args.kwargs
    assert arguments["thread_ts"] == "123.456"
    assert arguments["metadata"]["entities"][0]["external_ref"] == {"id": "F123", "type": "slack-file"}
    assert json.loads(post_example_file_card.CARD_RECORD.read_text(encoding="utf-8")) == {
        "state": "posted",
        "file_id": "F123",
        "channel_id": "C123",
        "message_ts": "123.789",
    }
    post_example_file_card.main()
    assert json.loads(post_example_file_card.CARD_RECORD.read_text(encoding="utf-8")) == {
        "state": "posted",
        "file_id": "F123",
        "channel_id": "C123",
        "message_ts": "124.000",
        "previous_message_timestamps": ["123.789"],
    }
    assert client.chat_postMessage.call_count == 2


def test_ambiguous_post_failure_does_not_block_a_repeat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["post_example_file_card"])
    client = Mock()
    client.files_info.return_value = {"file": {"id": "F123"}}
    client.chat_postMessage.side_effect = [RuntimeError("connection lost after send"), {"ts": "124.000"}]
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: client)

    with pytest.raises(RuntimeError, match="connection lost"):
        post_example_file_card.main()
    assert json.loads(post_example_file_card.CARD_RECORD.read_text(encoding="utf-8"))["state"] == "pending"
    post_example_file_card.main()
    assert json.loads(post_example_file_card.CARD_RECORD.read_text(encoding="utf-8"))["message_ts"] == "124.000"
    assert client.chat_postMessage.call_count == 2


def test_explicit_repost_preserves_the_previous_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(tmp_path, monkeypatch)
    post_example_file_card.CARD_RECORD.write_text(
        json.dumps({"state": "posted", "file_id": "F123", "channel_id": "C123", "message_ts": "123.789"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", ["post_example_file_card", "--repost"])
    client = Mock()
    client.files_info.return_value = {"file": {"id": "F123"}}
    client.chat_postMessage.return_value = {"ts": "124.000"}
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: client)

    post_example_file_card.main()

    assert json.loads(post_example_file_card.CARD_RECORD.read_text(encoding="utf-8")) == {
        "state": "posted",
        "file_id": "F123",
        "channel_id": "C123",
        "message_ts": "124.000",
        "previous_message_timestamps": ["123.789"],
    }
    client.chat_postMessage.assert_called_once()


def test_ambiguous_repost_preserves_known_history_on_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(tmp_path, monkeypatch)
    post_example_file_card.CARD_RECORD.write_text(
        json.dumps({"state": "posted", "file_id": "F123", "channel_id": "C123", "message_ts": "123.789"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", ["post_example_file_card", "--repost"])
    client = Mock()
    client.files_info.return_value = {"file": {"id": "F123"}}
    client.chat_postMessage.side_effect = [RuntimeError("connection lost after send"), {"ts": "125.000"}]
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: client)

    with pytest.raises(RuntimeError, match="connection lost"):
        post_example_file_card.main()
    pending = json.loads(post_example_file_card.CARD_RECORD.read_text(encoding="utf-8"))
    assert pending["state"] == "pending"
    assert pending["previous_message_timestamps"] == ["123.789"]
    post_example_file_card.main()
    updated = json.loads(post_example_file_card.CARD_RECORD.read_text(encoding="utf-8"))
    assert updated["state"] == "posted"
    assert updated["message_ts"] == "125.000"
    assert updated["previous_message_timestamps"] == ["123.789"]
    assert client.chat_postMessage.call_count == 2


def test_repost_flag_works_without_a_prior_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["post_example_file_card", "--repost"])
    client = Mock()
    client.files_info.return_value = {"file": {"id": "F123"}}
    client.chat_postMessage.return_value = {"ts": "123.789"}
    monkeypatch.setattr(post_example_file_card, "WebClient", lambda token: client)

    post_example_file_card.main()
    client.chat_postMessage.assert_called_once()


def _configure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    upload = tmp_path / "upload.json"
    upload.write_text(json.dumps({"file_id": "F123", "channel_id": "C123"}), encoding="utf-8")
    monkeypatch.setattr(post_example_file_card, "ROOT", tmp_path)
    monkeypatch.setattr(post_example_file_card, "UPLOAD_RECORD", upload)
    monkeypatch.setattr(post_example_file_card, "CARD_RECORD", tmp_path / "card.json")
    monkeypatch.setenv("SPV_PUBLIC_ORIGIN", "https://viewer.example.com")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
