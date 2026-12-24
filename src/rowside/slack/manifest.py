"""Packaged Slack app manifest renderer (`manifest_for_origin`) for one HTTPS origin.

Loads the bundled `manifest.json` template via `importlib.resources` and
substitutes deployment OAuth redirect and Events API URLs without contacting
Slack or embedding credentials.
"""

import json
from importlib import resources
from typing import Any

from rowside.slack.embed_policy import validate_viewer_origin


def manifest_for_origin(origin: str, *, bootstrap: bool = False) -> dict[str, Any]:
    """Load the packaged Slack manifest template and substitute `origin` into OAuth and Events URLs.

    Validates `origin` via `validate_viewer_origin`, sets
    `oauth_config.redirect_urls` to `["<origin>/slack/oauth_redirect"]`, and
    either removes `settings.event_subscriptions` (`bootstrap=True`) or sets
    its `request_url` to `"<origin>/slack/events"`.

    Raises:
        ValueError: If `origin` fails `validate_viewer_origin`.
    """
    normalized = validate_viewer_origin(origin)
    raw = resources.files("rowside.slack").joinpath("manifest.json").read_text(encoding="utf-8")
    manifest: dict[str, Any] = json.loads(raw)
    manifest["oauth_config"]["redirect_urls"] = [f"{normalized}/slack/oauth_redirect"]
    if bootstrap:
        del manifest["settings"]["event_subscriptions"]
    else:
        manifest["settings"]["event_subscriptions"]["request_url"] = f"{normalized}/slack/events"
    return manifest
