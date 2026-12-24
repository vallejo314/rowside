"""Environment and path loaders (`load_environment`, `runtime_path`) for CLI launchers.

Keeps explicit `--env-file` profiles isolated so credentials and limits from
one Slack app don't leak into another from the shell or root `.env`.
"""

import os
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values

from rowside.settings import reject_legacy_settings


def load_environment(root: Path, env_file: Path | None = None) -> dict[str, str]:
    """Load environment variables from root `.env` or an isolated profile file.

    Reads dotenv files with `interpolate=False` so `$` stays literal and
    profile values cannot expand `${VAR}` from `os.environ`.

    - Without `env_file`: starts from `os.environ` and fills missing keys from
      `root / ".env"` if it exists, so shell variables win. Rejects legacy keys
      in either source.
    - With `env_file`: strips all `SLACK_*`, `ROWSIDE_*`, `SPV_*`, and legacy
      demo port keys from `os.environ`, rejects legacy keys in the profile, and
      loads only `SLACK_*` and `ROWSIDE_*` keys from that profile while keeping
      unrelated system variables like `PATH`.

    Args:
        root: Checkout or deployment root used to resolve relative paths and
            find the default `.env`.
        env_file: Optional profile path (resolved relative to `root`, with `~`
            expanded). Must point to an existing file.

    Raises:
        ValueError: If `env_file` doesn't exist or an inspected setting uses a
            pre-rename name.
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
    """Resolve a path setting relative to `root`, not the profile file.

    Empty strings fall back to `default`, and a leading `~` is expanded first.
    """
    return (root / Path(environ.get(name) or default).expanduser()).resolve()


def _app_setting(name: str) -> bool:
    return name.startswith(("SLACK_", "ROWSIDE_", "SPV_")) or name in {"API_WEB_DEMO_PORT", "FRONTEND_WEB_DEMO_PORT"}
