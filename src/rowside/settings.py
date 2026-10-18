"""Validate application setting names before using runtime defaults."""

from collections.abc import Mapping


def reject_legacy_settings(environ: Mapping[str, object]) -> None:
    """Reject obsolete names so configured resource limits are not lost."""
    legacy = sorted(
        name for name in environ if name.startswith("SPV_") or name in {"API_WEB_DEMO_PORT", "FRONTEND_WEB_DEMO_PORT"}
    )
    if legacy:
        raise ValueError("Rename obsolete settings to ROWSIDE_*: " + ", ".join(legacy))
