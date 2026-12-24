"""Local StarRocks demo resource registration CLI.

Creates or updates `.tools/db-resources.local.json` with the `starrocks-demo`
grant after validating `.tools/starrocks-demo-reader.secret` and existing
workspace entries.
"""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from rowside.domain.db_resource import STARROCKS_DEMO_NETWORK, DatabaseResourceRegistry

from .reader_password import validate_reader_password

ROOT = Path(__file__).resolve().parents[2]
READER_SECRET_PATH = ROOT / ".tools" / "starrocks-demo-reader.secret"
RESOURCES_PATH = ROOT / ".tools" / "db-resources.local.json"


def main() -> int:
    """Create or update `.tools/db-resources.local.json` with the `starrocks-demo` grant.

    Requires `--team-id`, `--user-id`, and `.tools/starrocks-demo-reader.secret`
    from root Compose startup. Preserves existing JSON entries when the
    registry file already exists, rejects cross-team or duplicate
    `starrocks-demo` grants, and writes atomically without storing the
    password. Returns `0` on success or `1` on validation or OS errors.
    """
    parser = argparse.ArgumentParser(prog="pixi run -e dev python -m sql.starrocks_demo.manage")
    parser.add_argument("action", choices=("configure",))
    parser.add_argument("--team-id")
    parser.add_argument("--user-id")
    args = parser.parse_args()
    if args.action == "configure" and (not args.team_id or not args.user_id):
        parser.error("Configure requires --team-id and --user-id")
    try:
        _configure(args.team_id, args.user_id)
    except (OSError, ValueError) as error:
        print(f"StarRocks demo setup failed: {error}", file=sys.stderr)
        return 1
    return 0


def _reader_password() -> str:
    if READER_SECRET_PATH.is_symlink():
        raise ValueError("The StarRocks demo secret path must not be a symbolic link")
    if not READER_SECRET_PATH.is_file():
        raise ValueError("Start the root Compose stack first to create the ignored reader password")
    secret = READER_SECRET_PATH.read_text(encoding="utf-8").strip()
    validate_reader_password(secret)
    return secret


def _configure(team_id: str, user_id: str) -> None:
    _reader_password()
    if RESOURCES_PATH.is_symlink():
        raise ValueError("The local database registry path must not be a symbolic link")
    try:
        if RESOURCES_PATH.is_file():
            data = json.loads(RESOURCES_PATH.read_text(encoding="utf-8"))
        else:
            data = {"resources": []}
        registry = DatabaseResourceRegistry.model_validate(data)
    except ValueError as error:
        raise ValueError("The local database registry is invalid") from error
    if any(resource.team_id != team_id for resource in registry.resources):
        raise ValueError("The existing database resources belong to another workspace")
    if any(resource.id == "starrocks-demo" for resource in registry.resources):
        raise ValueError("The StarRocks demo resource already exists; edit its grant explicitly")

    # Preserve existing JSON values when appending, including grant order and omitted defaults.
    resources = data.setdefault("resources", [])
    resources.append(
        {
            "id": "starrocks-demo",
            "label": "StarRocks Demo",
            "kind": "starrocks",
            "team_id": team_id,
            "allowed_user_ids": [user_id],
            "host": "starrocks",
            "port": 9030,
            "database": "rowside_demo",
            "username": "rowside_reader",
            "password_file": ".tools/starrocks-demo-reader.secret",
            "docker_network": STARROCKS_DEMO_NETWORK,
            "transport": "starrocks_demo",
        }
    )
    # Revalidate the proposed registry to enforce the resource limit after appending.
    try:
        DatabaseResourceRegistry.model_validate(data)
    except ValueError as error:
        raise ValueError("The StarRocks grant is invalid or the local database registry is full") from error
    RESOURCES_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".db-resources-", dir=RESOURCES_PATH.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(data, indent=2) + "\n")
        os.replace(temporary, RESOURCES_PATH)
    finally:
        Path(temporary).unlink(missing_ok=True)
    print(f"Configured StarRocks Demo for {team_id}/{user_id}; no password is in the registry.")


if __name__ == "__main__":
    raise SystemExit(main())
