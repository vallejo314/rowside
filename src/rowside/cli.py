"""Top-level `rowside` operator CLI entrypoint and Slack manifest subcommand.

Routes `doctor`, `slack-manifest`, `post-card`, and `generate-demo-files`
subcommands for deployment checks, manifest rendering, and demo setup.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from rowside.ops.cards import run_post_card
from rowside.ops.demo_files import run_generate_demo_files
from rowside.ops.doctor import run_doctor_cli
from rowside.runtime_environment import load_environment
from rowside.slack.manifest import manifest_for_origin


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the top-level `rowside` subcommand and forward remaining arguments.

    Catches `ValueError` and `RuntimeError` from subcommands, printing the
    message to `stderr` and returning `1`. Argument-parsing errors exit via
    `argparse` (`SystemExit`).
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="rowside", description="Rowside operator CLI")
    parser.add_argument(
        "command",
        choices=("doctor", "slack-manifest", "post-card", "generate-demo-files"),
        help="Operator subcommand",
    )
    if not arguments or arguments[0] in ("-h", "--help"):
        parser.parse_args(arguments)
        return 0
    command = parser.parse_args(arguments[:1]).command
    rest = arguments[1:]
    try:
        if command == "doctor":
            return run_doctor_cli(rest)
        if command == "slack-manifest":
            return run_slack_manifest_cli(rest)
        if command == "post-card":
            return run_post_card(rest)
        return run_generate_demo_files(rest)
    except (ValueError, RuntimeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


def run_slack_manifest_cli(
    argv: Sequence[str] | None = None, *, root: Path | None = None, prog: str = "rowside slack-manifest"
) -> int:
    """Render the packaged Slack manifest template to stdout or `--output` without contacting Slack.

    Uses `--origin` when given, or reads `ROWSIDE_PUBLIC_ORIGIN` via
    `load_environment` rooted at `root` (defaulting to `Path.cwd()`). Exits via
    `argparse` if no origin is configured, raises `ValueError` if `--env-file`
    or the origin is invalid, omits `event_subscriptions` when `--bootstrap` is
    passed, and creates parent directories before writing `--output`. Returns
    `0` on success.
    """
    base_root = root if root is not None else Path.cwd()
    parser = argparse.ArgumentParser(prog=prog, description="Render the Rowside Slack app manifest")
    parser.add_argument("--origin", help="Public HTTPS origin; otherwise read ROWSIDE_PUBLIC_ORIGIN")
    parser.add_argument("--env-file", type=Path, help="Profile containing ROWSIDE_PUBLIC_ORIGIN")
    parser.add_argument("--bootstrap", action="store_true", help="Omit event subscriptions until the backend is ready")
    parser.add_argument("--output", type=Path, help="Write a local JSON file instead of printing the manifest")
    args = parser.parse_args(argv)
    origin = args.origin or load_environment(base_root, args.env_file).get("ROWSIDE_PUBLIC_ORIGIN")
    if not origin:
        parser.error("Provide --origin or ROWSIDE_PUBLIC_ORIGIN")
    rendered = json.dumps(manifest_for_origin(origin, bootstrap=args.bootstrap), indent=2) + "\n"
    if args.output is None:
        print(rendered, end="")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
        print(f"Wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
