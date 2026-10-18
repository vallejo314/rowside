"""Render the Rowside Slack manifest for one HTTPS deployment origin."""

import argparse
import json
from pathlib import Path
from typing import Any

from rowside.runtime_environment import load_environment
from rowside.slack.work_object_details import file_entity_url

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    """Render a local manifest without contacting Slack or including secrets."""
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
    """Build an app manifest with deployment URLs and optional event delivery."""
    file_entity_url(origin, "F0")
    origin = origin.rstrip("/")
    manifest: dict[str, Any] = json.loads((ROOT / "slack/manifest.json").read_text(encoding="utf-8"))
    manifest["oauth_config"]["redirect_urls"] = [f"{origin}/slack/oauth_redirect"]
    if bootstrap:
        del manifest["settings"]["event_subscriptions"]
    else:
        manifest["settings"]["event_subscriptions"]["request_url"] = f"{origin}/slack/events"
    return manifest


if __name__ == "__main__":
    main()
