"""Slack app manifest renderer (`manifest_for_origin`, `main`) for one HTTPS deployment origin.

Substitutes deployment OAuth redirect and Events API URLs into
`slack/manifest.json` without contacting Slack or embedding credentials.
"""

import argparse
import json
from pathlib import Path
from typing import Any

from rowside.runtime_environment import load_environment
from rowside.slack.embed_policy import validate_viewer_origin

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    """Render `slack/manifest.json` to stdout or `--output` without contacting Slack.

    Accepts `--origin` (taking precedence over `--env-file` /
    `ROWSIDE_PUBLIC_ORIGIN`), `--bootstrap` to omit event subscriptions, and
    `--output` to write a JSON file. Exits via `parser.error` if neither
    `--origin` nor `ROWSIDE_PUBLIC_ORIGIN` is set.
    """
    parser = argparse.ArgumentParser(description="Render the Rowside Slack app manifest")
    parser.add_argument("--origin", help="Public HTTPS origin; otherwise read ROWSIDE_PUBLIC_ORIGIN")
    parser.add_argument("--env-file", type=Path, help="Profile containing ROWSIDE_PUBLIC_ORIGIN")
    parser.add_argument("--bootstrap", action="store_true", help="Omit event subscriptions until the backend is ready")
    parser.add_argument("--output", type=Path, help="Write a local JSON file instead of printing the manifest")
    args = parser.parse_args()
    origin = args.origin or load_environment(ROOT, args.env_file).get("ROWSIDE_PUBLIC_ORIGIN")
    if not origin:
        parser.error("Provide --origin or ROWSIDE_PUBLIC_ORIGIN")
    rendered = json.dumps(manifest_for_origin(origin, bootstrap=args.bootstrap), indent=2) + "\n"
    if args.output is None:
        print(rendered, end="")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
        print(f"Wrote {args.output}")


def manifest_for_origin(origin: str, *, bootstrap: bool = False) -> dict[str, Any]:
    """Load `slack/manifest.json` and substitute `origin` into OAuth and Events API URLs.

    Validates `origin` via `validate_viewer_origin`, sets
    `oauth_config.redirect_urls` to `["<origin>/slack/oauth_redirect"]`, and
    either removes `settings.event_subscriptions` (`bootstrap=True`) or sets
    its `request_url` to `"<origin>/slack/events"`.

    Raises:
        ValueError: If `origin` fails `validate_viewer_origin`.
    """
    origin = validate_viewer_origin(origin)
    manifest: dict[str, Any] = json.loads((ROOT / "slack/manifest.json").read_text(encoding="utf-8"))
    manifest["oauth_config"]["redirect_urls"] = [f"{origin}/slack/oauth_redirect"]
    if bootstrap:
        del manifest["settings"]["event_subscriptions"]
    else:
        manifest["settings"]["event_subscriptions"]["request_url"] = f"{origin}/slack/events"
    return manifest


if __name__ == "__main__":
    main()
