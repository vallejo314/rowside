#!/usr/bin/env python3
"""DigitalOcean droplet provisioning helper for Rowside config, secrets, certs, and images.

Consumes `/root/.rowside-stage/payload.json`, replaces each target file under
`/etc/rowside` atomically with explicit permissions, pulls worker and Compose
images, and always scrubs the staged payload and registry login in `finally`.
"""

import json
import os
import subprocess
from pathlib import Path

STAGE_DIR = Path("/root/.rowside-stage")
PAYLOAD_PATH = STAGE_DIR / "payload.json"
ENV_PATH = Path("/etc/rowside/.env")
DB_DIR = Path("/etc/rowside/db")
DB_RESOURCES_PATH = DB_DIR / "db-resources.json"
SECRETS_DIR = DB_DIR / "secrets"
CERTS_DIR = DB_DIR / "certs"


def write_atomic(path: Path, text: str, mode: int) -> None:
    """Write UTF-8 `text` to a `.tmp` sibling, apply exact `mode` (overriding umask), and replace `path`.

    Creates parent directories as needed and unlinks the `.tmp` file if
    writing, `chmod`, or `os.replace` raises.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def sync_directory(directory: Path, desired: dict[str, str], *, suffix: str, mode: int, dir_mode: int) -> None:
    r"""Atomically write every file in `desired` and delete stale files matching `suffix`.

    Creates `directory` if needed, applies `dir_mode`, and leaves files not
    ending with `suffix` untouched. Raises `ValueError` if any filename in
    `desired` contains `/` or `\` or does not end with `suffix`.
    """
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, dir_mode)
    for name, value in desired.items():
        if "/" in name or "\\" in name or not name.endswith(suffix):
            raise ValueError(f"Refusing unsafe filename: {name}")
        write_atomic(directory / name, value, mode)
    for existing in directory.glob(f"*{suffix}"):
        if existing.name not in desired:
            existing.unlink()


def main() -> None:
    """Install staged payload files, pull required images, and scrub staging credentials.

    Writes `/etc/rowside/.env` (`0600`), writes or removes `db-resources.json`
    (`0644`), and syncs `.secret` (`0600`) and `.crt` (`0644`) directories.
    Logs into `registry_host` via stdin only when registry credentials are
    present, pulls `worker_images` and Compose images, and always runs
    best-effort `docker logout` plus unlinking `PAYLOAD_PATH` in `finally`.
    """
    logged_in_registry: str | None = None
    try:
        data = json.loads(PAYLOAD_PATH.read_text(encoding="utf-8"))
        write_atomic(ENV_PATH, data["env"], 0o600)
        if data["db_resources"] is not None:
            write_atomic(DB_RESOURCES_PATH, data["db_resources"] + "\n", 0o644)
        else:
            DB_RESOURCES_PATH.unlink(missing_ok=True)

        sync_directory(SECRETS_DIR, data["secrets"], suffix=".secret", mode=0o600, dir_mode=0o711)
        sync_directory(CERTS_DIR, data["certs"], suffix=".crt", mode=0o644, dir_mode=0o755)

        registry = data.get("registry_host")
        ghcr_user = data.get("ghcr_user")
        ghcr_token = data.get("ghcr_token")
        if registry and ghcr_user and ghcr_token:
            subprocess.run(
                ["docker", "login", registry, "-u", ghcr_user, "--password-stdin"],
                input=ghcr_token,
                text=True,
                check=True,
            )
            logged_in_registry = registry

        for image in data["worker_images"]:
            subprocess.run(["docker", "pull", image], check=True)
        subprocess.run(["docker", "compose", "--env-file", str(ENV_PATH), "pull"], cwd="/etc/rowside", check=True)
    finally:
        if logged_in_registry is not None:
            subprocess.run(["docker", "logout", logged_in_registry], check=False)
        PAYLOAD_PATH.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
