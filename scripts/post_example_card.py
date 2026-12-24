"""CLI dispatcher for posting synthetic file or database-reader Slack cards.

Routes `file` and `db` subcommands to `post_example_file_card` and
`post_example_db_card`, forwarding all remaining options unchanged.
"""

import argparse
import sys

from scripts import post_example_db_card, post_example_file_card


def main(argv: list[str] | None = None) -> None:
    """Parse the card `kind` (`file` or `db`) from `argv` (or `sys.argv[1:]`) and dispatch remaining arguments."""
    arguments = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(prog="pixi run post-example-card", description="Post a synthetic Rowside card")
    parser.add_argument("kind", choices=("file", "db"), help="Card type")
    if not arguments or arguments[0] in ("-h", "--help"):
        parser.parse_args(arguments)
        return
    kind = parser.parse_args(arguments[:1]).kind
    if kind == "file":
        post_example_file_card.main(arguments[1:])
    else:
        post_example_db_card.main(arguments[1:])


if __name__ == "__main__":
    main()
