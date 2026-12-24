"""Check the packaged Slack app manifest stays in sync with `slack/manifest.json`."""

import json
from importlib import resources
from pathlib import Path

import pytest

from rowside.slack.manifest import manifest_for_origin

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_packaged_manifest_matches_repository_manifest_template() -> None:
    repo_manifest = json.loads((REPO_ROOT / "slack/manifest.json").read_text(encoding="utf-8"))
    packaged_manifest = json.loads(
        resources.files("rowside.slack").joinpath("manifest.json").read_text(encoding="utf-8")
    )
    assert packaged_manifest == repo_manifest


def test_manifest_for_origin_substitutes_urls_and_supports_bootstrap() -> None:
    full = manifest_for_origin("https://rowside.example.com/")
    assert full["oauth_config"]["redirect_urls"] == ["https://rowside.example.com/slack/oauth_redirect"]
    assert full["settings"]["event_subscriptions"]["request_url"] == "https://rowside.example.com/slack/events"
    assert "{{PUBLIC_ORIGIN}}" not in json.dumps(full)

    bootstrap = manifest_for_origin("https://rowside.example.com", bootstrap=True)
    assert "event_subscriptions" not in bootstrap["settings"]
    assert bootstrap["oauth_config"] == full["oauth_config"]


def test_manifest_for_origin_rejects_insecure_origin() -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        manifest_for_origin("http://rowside.example.com")
