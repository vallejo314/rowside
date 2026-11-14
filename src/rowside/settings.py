"""Define shared runtime path defaults and reject obsolete setting names."""

from collections.abc import Mapping

DEFAULT_OAUTH_DATABASE = "data/rowside/oauth.sqlite3"
DEFAULT_PRIVATE_FILE_ROOT = "data/rowside/private-files"
DEFAULT_STATE_DIRECTORY = "data/rowside/viewer-state"
DEFAULT_FRONTEND_DIST = "frontend/dist"
DEFAULT_POST_RECORD_DIRECTORY = ".tools/rowside"


def reject_legacy_settings(environ: Mapping[str, object]) -> None:
    """Reject obsolete names so configured resource limits are not lost."""
    legacy = sorted(
        name for name in environ if name.startswith("SPV_") or name in {"API_WEB_DEMO_PORT", "FRONTEND_WEB_DEMO_PORT"}
    )
    if legacy:
        raise ValueError("Rename obsolete settings to ROWSIDE_*: " + ", ".join(legacy))
