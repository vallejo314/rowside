"""Slack app manifest renderer (`manifest_for_origin`, `main`) for one HTTPS deployment origin.

Delegates to `rowside.slack.manifest.manifest_for_origin` and
`rowside.cli.run_slack_manifest_cli` while keeping Pixi's `slack-manifest`
task rooted at the repository checkout.
"""

from pathlib import Path

from rowside.cli import run_slack_manifest_cli
from rowside.slack.manifest import manifest_for_origin as manifest_for_origin

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    """Render the Rowside Slack manifest to stdout or `--output` without contacting Slack."""
    run_slack_manifest_cli(root=ROOT, prog="pixi run slack-manifest")


if __name__ == "__main__":
    main()
