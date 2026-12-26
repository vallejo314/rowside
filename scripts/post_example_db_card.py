"""Repo-rooted CLI wrapper for posting a synthetic database-reader Item card.

Pins `root` to the checkout directory before calling
`rowside.ops.cards.run_post_db_card` for Pixi's `post-example-card db` task.
"""

from pathlib import Path

from slack_sdk import WebClient as WebClient

from rowside.ops.cards import run_post_db_card

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> None:
    """Post a synthetic database-reader Item card to Slack from `argv` (or `sys.argv[1:]`)."""
    run_post_db_card(argv, root=ROOT, client_factory=WebClient, prog="pixi run post-example-card db")


if __name__ == "__main__":
    main()
