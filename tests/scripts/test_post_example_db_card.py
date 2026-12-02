"""Check synthetic DB card posting without contacting Slack."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import post_example_db_card


def test_dry_run_uses_the_previous_demo_channel_without_sending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _profile(tmp_path, monkeypatch)
    record = tmp_path / ".tools" / "rowside" / "example-file-card.json"
    record.parent.mkdir(parents=True)
    record.write_text('{"channel_id":"C123"}', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["post-example-db-card", "--dry-run"])
    monkeypatch.setattr(post_example_db_card, "WebClient", lambda **kwargs: pytest.fail("Contacted Slack"))

    post_example_db_card.main()

    assert "C123" in capsys.readouterr().out
    assert not (record.parent / "example-db-card.json").exists()


def test_repeat_posts_a_new_item_card_without_a_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _profile(tmp_path, monkeypatch)
    posted: list[dict[str, Any]] = []

    class FakeClient:
        def __init__(self) -> None:
            self.chat_postMessage = self._chat_post_message

        def _chat_post_message(self, **kwargs: Any) -> dict[str, str]:
            posted.append(kwargs)
            return {"ts": f"123.{len(posted)}"}

    monkeypatch.setattr(post_example_db_card, "WebClient", lambda **kwargs: FakeClient())
    monkeypatch.setattr(sys, "argv", ["post-example-db-card", "C123"])

    post_example_db_card.main()

    assert posted[0]["metadata"]["entities"][0]["entity_type"] == "slack#/entities/item"
    record = tmp_path / ".tools" / "rowside" / "example-db-card.json"
    assert json.loads(record.read_text(encoding="utf-8"))["state"] == "posted"
    monkeypatch.setattr(sys, "argv", ["post-example-db-card"])
    post_example_db_card.main()

    assert len(posted) == 2
    assert posted[1]["channel"] == "C123"
    assert json.loads(record.read_text(encoding="utf-8"))["previous_message_timestamps"] == ["123.1"]


def _profile(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(post_example_db_card, "ROOT", root)
    monkeypatch.delenv("ROWSIDE_POST_RECORD_DIRECTORY", raising=False)
    monkeypatch.delenv("ROWSIDE_PUBLIC_ORIGIN", raising=False)
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    (root / ".env").write_text(
        "ROWSIDE_PUBLIC_ORIGIN=https://viewer.example.com\nSLACK_BOT_TOKEN=xoxb-fake\n", encoding="utf-8"
    )
