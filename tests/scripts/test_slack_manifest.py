import json
import sys
from pathlib import Path

import pytest

from scripts import slack_manifest


def test_manifest_uses_one_origin_for_events_and_oauth() -> None:
    manifest = slack_manifest.manifest_for_origin("https://rowside.example.com/")

    assert manifest["oauth_config"]["redirect_urls"] == ["https://rowside.example.com/slack/oauth_redirect"]
    assert manifest["settings"]["event_subscriptions"] == {
        "request_url": "https://rowside.example.com/slack/events",
        "bot_events": ["entity_details_requested"],
    }
    assert manifest["settings"]["socket_mode_enabled"] is False
    assert manifest["features"]["rich_previews"] == {
        "is_active": True,
        "allow_same_origin": True,
        "entity_types": ["slack#/entities/file", "slack#/entities/item"],
    }
    assert "{{PUBLIC_ORIGIN}}" not in json.dumps(manifest)


def test_bootstrap_manifest_keeps_oauth_but_defers_endpoint_verification() -> None:
    bootstrap = slack_manifest.manifest_for_origin("https://rowside.example.com", bootstrap=True)
    full = slack_manifest.manifest_for_origin("https://rowside.example.com")

    assert "event_subscriptions" not in bootstrap["settings"]
    assert "event_subscriptions" in full["settings"]
    assert bootstrap["oauth_config"] == full["oauth_config"]


@pytest.mark.parametrize(
    "origin", ["http://rowside.example.com", "https://rowside.example.com/path", "https://slack.com"]
)
def test_invalid_origin_is_rejected_before_rendering(origin: str) -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        slack_manifest.manifest_for_origin(origin)


def test_manifest_cli_needs_only_the_origin_and_writes_no_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = tmp_path / "new.env"
    profile.write_text(
        "ROWSIDE_PUBLIC_ORIGIN=https://rowside.example.com\nSLACK_CLIENT_SECRET=private\n", encoding="utf-8"
    )
    output = tmp_path / "generated/manifest.json"
    monkeypatch.setattr(
        sys, "argv", ["slack-manifest", "--env-file", str(profile), "--bootstrap", "--output", str(output)]
    )

    slack_manifest.main()

    rendered = output.read_text(encoding="utf-8")
    assert "private" not in rendered
    assert "SLACK_CLIENT_SECRET" not in rendered
    assert "event_subscriptions" not in json.loads(rendered)["settings"]
