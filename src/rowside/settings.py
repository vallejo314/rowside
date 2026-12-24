"""Default runtime paths (`DEFAULT_*`) and pre-rename env var guard (`reject_legacy_settings`).

Keeps gitignored storage paths (OAuth DB, downloaded Slack files, saved viewer
state, built frontend assets, and demo posting records) in one place and fails
fast if old `SPV_*` settings are still present.
"""

from collections.abc import Mapping

DEFAULT_OAUTH_DATABASE = "data/rowside/oauth.sqlite3"
DEFAULT_PRIVATE_FILE_ROOT = "data/rowside/private-files"
DEFAULT_STATE_DIRECTORY = "data/rowside/viewer-state"
DEFAULT_FRONTEND_DIST = "frontend/dist"
DEFAULT_POST_RECORD_DIRECTORY = ".tools/rowside"


def reject_legacy_settings(environ: Mapping[str, object]) -> None:
    """Raise `ValueError` if any pre-rename env vars are still set.

    Rejects `SPV_*`, `API_WEB_DEMO_PORT`, and `FRONTEND_WEB_DEMO_PORT` so
    configured memory, export, or port limits aren't silently ignored after
    the Rowside rename. The error lists sorted key names only, never values.
    """
    legacy = sorted(
        name for name in environ if name.startswith("SPV_") or name in {"API_WEB_DEMO_PORT", "FRONTEND_WEB_DEMO_PORT"}
    )
    if legacy:
        raise ValueError("Rename obsolete settings to ROWSIDE_*: " + ", ".join(legacy))
