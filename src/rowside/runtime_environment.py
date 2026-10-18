"""Load one app profile without mixing credentials from another app."""

import os
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values

from rowside.settings import reject_legacy_settings


def load_environment(root: Path, env_file: Path | None = None) -> dict[str, str]:
    """Load an explicit app profile, or use process values over the default .env.

    An explicit profile supplies all Slack and Rowside values. It cannot inherit
    missing credentials or settings from the calling shell or the default file.
    """
    env = dict(os.environ)
    path = (root / env_file.expanduser()).resolve() if env_file is not None else root / ".env"
    if env_file is not None and not path.is_file():
        raise ValueError("The selected environment profile does not exist")
    values = (
        {name: value for name, value in dotenv_values(path, interpolate=False).items() if isinstance(value, str)}
        if path.is_file()
        else {}
    )
    if env_file is not None:
        env = {name: value for name, value in env.items() if not _app_setting(name)}
        reject_legacy_settings(values)
        env.update({name: value for name, value in values.items() if _app_setting(name)})
    else:
        reject_legacy_settings({**values, **env})
        for name, value in values.items():
            env.setdefault(name, value)
    return env


def runtime_path(root: Path, environ: Mapping[str, str], name: str, default: str) -> Path:
    """Resolve configured paths relative to the checkout, not the profile file."""
    return (root / Path(environ.get(name) or default).expanduser()).resolve()


def _app_setting(name: str) -> bool:
    return name.startswith(("SLACK_", "ROWSIDE_", "SPV_")) or name in {"API_WEB_DEMO_PORT", "FRONTEND_WEB_DEMO_PORT"}
