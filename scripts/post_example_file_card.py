"""Slack CLI for uploading a synthetic fixture and replying with its Work Object file card.

Delegates to `rowside.ops.cards.run_post_file_card` while keeping Pixi's
`post-example-card file` task rooted at the repository checkout.
"""

from pathlib import Path

from slack_sdk import WebClient as WebClient

from rowside.ops.cards import SHARE_RETRY_DELAYS, run_post_file_card

ROOT = Path(__file__).resolve().parent.parent
_SHARE_RETRY_DELAYS = SHARE_RETRY_DELAYS


def main(argv: list[str] | None = None) -> None:
    """Generate, upload, and attach a Work Object card for a synthetic fixture."""
    run_post_file_card(
        argv,
        root=ROOT,
        client_factory=WebClient,
        share_retry_delays=_SHARE_RETRY_DELAYS,
        prog="pixi run post-example-card file",
    )


if __name__ == "__main__":
    main()
