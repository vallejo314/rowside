"""Repository-rooted wrapper for Pixi's `slack-manifest` task.

Re-exports `manifest_for_origin` and delegates CLI execution to
`rowside.cli.run_slack_manifest_cli` with `root` pinned to the repo checkout.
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
