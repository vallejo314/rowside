"""Local demo `.env` and reader secret mount-path bootstrapper (`prepare_local_settings`).

Migrates legacy `.tools` demo passwords once, syncs host UID/GID settings,
validates reader passwords, and creates missing secret mount files before
Docker Compose runs.
"""

import os
import re
import subprocess
import tempfile
from pathlib import Path

from dotenv import dotenv_values

from sql.starrocks_demo.reader_password import validate_reader_password


def prepare_local_settings(root: Path) -> None:
    """Prepare private `.tools` state, `.env` overrides, and reader secret mount paths under `root`.

    Creates `<root>/.tools` (`0o700` on POSIX) and imports legacy password files
    into `.env` once until `.tools/.compose-migrated` exists; after migration,
    `.tools/pg-demo.env`'s admin password is still checked against the retained
    database volume. Validates host UID/GID settings, reader passwords
    (`ROWSIDE_PG_READER_PASSWORD` >= 16 chars and
    `ROWSIDE_STARROCKS_READER_PASSWORD` via `validate_reader_password`), and
    mount paths before atomically updating `<root>/.env` (`0o600` on POSIX).

    Preserves existing reader secret files and creates empty placeholders when
    missing so Compose does not bind-mount directories; Compose setup refreshes
    their contents.

    Raises:
        ValueError: If `.tools`, `.env`, or a password path is a symlink,
            `.tools` is unwritable on POSIX, a reader secret mount path is a
            directory, a password is missing, invalid, or unquotable, `.env` or
            `os.environ` conflicts with migrated passwords, or `os.environ`
            conflicts with host UID/GID.
    """
    private = root / ".tools"
    if private.is_symlink():
        raise ValueError("The local tools directory must not be a symbolic link")
    private.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix" and not os.access(private, os.R_OK | os.W_OK | os.X_OK):
        raise ValueError("The local .tools directory is not writable. Restore ownership before running setup-demo")
    if os.name == "posix":
        private.chmod(0o700)

    legacy, legacy_admin, migrated = _legacy_settings(private)
    target = root / ".env"
    values = {**legacy, **_host_ids()}
    changes = _planned_env_changes(target, values, legacy_admin, migrated)
    reader_files = _reader_file_paths(private, target, values)
    _apply_env_changes(target, changes)
    for path in reader_files:
        _ensure_reader_file(path)
    if legacy_admin and not migrated.is_file():
        migrated.write_text("v1\n", encoding="utf-8")


def _legacy_settings(private: Path) -> tuple[dict[str, str], str | None, Path]:
    """Read old passwords once without overriding later reader rotations."""
    values: dict[str, str] = {}
    old_pg = private / "pg-demo.env"
    old_sr = private / "starrocks-demo-reader.secret"
    migrated = private / ".compose-migrated"
    for path in (old_pg, old_sr, migrated):
        if path.is_symlink():
            raise ValueError("A legacy demo password path must not be a symbolic link")
    if os.name == "posix":
        for path in (old_pg, old_sr):
            if path.is_file():
                path.chmod(0o600)

    legacy_admin: str | None = None
    if old_pg.is_file():
        passwords = dotenv_values(old_pg, interpolate=False)
        legacy_admin = passwords.get("ROWSIDE_PG_ADMIN_PASSWORD")
        if not legacy_admin:
            raise ValueError("The legacy PostgreSQL admin password is missing")
        if not migrated.is_file():
            # The marker prevents this old reader value from undoing a later .env change.
            values["ROWSIDE_PG_ADMIN_PASSWORD"] = legacy_admin
            reader = passwords.get("ROWSIDE_PG_READER_PASSWORD")
            if not reader:
                raise ValueError("The legacy PostgreSQL reader password is missing")
            values["ROWSIDE_PG_READER_PASSWORD"] = reader
            if old_sr.is_file():
                password = old_sr.read_text(encoding="utf-8").strip()
                if not password:
                    raise ValueError("The legacy StarRocks reader password is empty")
                values["ROWSIDE_STARROCKS_READER_PASSWORD"] = password
    return values, legacy_admin, migrated


def _host_ids() -> dict[str, str]:
    """Use the host account for Linux bind mounts and container root on Windows."""
    if os.name == "posix":
        return {
            "ROWSIDE_LOCAL_UID": subprocess.check_output(["id", "-u"], text=True).strip(),
            "ROWSIDE_LOCAL_GID": subprocess.check_output(["id", "-g"], text=True).strip(),
        }
    return {"ROWSIDE_LOCAL_UID": "0", "ROWSIDE_LOCAL_GID": "0"}


def _planned_env_changes(
    target: Path, values: dict[str, str], legacy_admin: str | None, migrated: Path
) -> dict[str, str]:
    """Plan .env updates and reject conflicting overrides."""
    if target.is_symlink():
        raise ValueError("The ignored .env path must not be a symbolic link")
    current = dotenv_values(target, interpolate=False)
    defaults = dotenv_values(target.with_name(".env.example"), interpolate=False)

    if legacy_admin and migrated.is_file():
        effective_admin = os.environ.get("ROWSIDE_PG_ADMIN_PASSWORD") or current.get("ROWSIDE_PG_ADMIN_PASSWORD")
        if effective_admin != legacy_admin:
            raise ValueError("The PostgreSQL admin password conflicts with the retained database volume")

    changed: dict[str, str] = {}
    for key, value in values.items():
        existing = current.get(key)
        if key in {"ROWSIDE_LOCAL_UID", "ROWSIDE_LOCAL_GID"}:
            if os.environ.get(key) and os.environ[key] != value:
                raise ValueError(f"The exported {key} differs from the host account")
            if existing != value:
                changed[key] = value
            continue
        if os.environ.get(key) and os.environ[key] != value:
            raise ValueError(f"The exported {key} conflicts with the existing demo")
        if existing and existing not in {value, defaults.get(key)}:
            raise ValueError(f"The ignored .env {key} conflicts with the existing demo")
        if existing != value:
            changed[key] = value

    return changed


def _apply_env_changes(target: Path, changed: dict[str, str]) -> None:
    if changed:
        _write_env_values(target, changed)
        print("Updated ignored .env with local demo settings")
    if os.name == "posix" and target.is_file():
        target.chmod(0o600)


def _write_env_values(target: Path, changed: dict[str, str]) -> None:
    lines = target.read_text(encoding="utf-8").splitlines() if target.is_file() else []
    for key, value in changed.items():
        encoded = _encode_env_value(value)
        pattern = re.compile(rf"^\s*(?:export\s+)?{re.escape(key)}\s*=")
        indices = [index for index, line in enumerate(lines) if pattern.match(line)]
        if indices:
            for index in indices:
                lines[index] = f"{key}={encoded}"
        else:
            lines.append(f"{key}={encoded}")
    descriptor, temporary = tempfile.mkstemp(prefix=".env-", dir=target.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write("\n".join(lines) + "\n")
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _encode_env_value(value: str) -> str:
    """Quote values that .env parsers would otherwise trim or interpolate."""
    if re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return value
    if any(character in value for character in ("\\", "\r", "\n", "\0")):
        raise ValueError("A legacy password needs manual quoting in .env")
    return "'" + value.replace("'", "\\'") + "'"


def _reader_file_paths(private: Path, target: Path, values: dict[str, str]) -> tuple[Path, ...]:
    """Validate both reader settings and mount paths before updating .env."""
    if target.is_symlink():
        raise ValueError("The ignored .env path must not be a symbolic link")
    configured = dotenv_values(target, interpolate=False)
    defaults = dotenv_values(target.with_name(".env.example"), interpolate=False)
    paths: list[Path] = []
    for key, name in (
        ("ROWSIDE_PG_READER_PASSWORD", "pg-demo-reader.secret"),
        ("ROWSIDE_STARROCKS_READER_PASSWORD", "starrocks-demo-reader.secret"),
    ):
        reader_password = os.environ.get(key) or values.get(key) or configured.get(key) or defaults.get(key)
        if key == "ROWSIDE_STARROCKS_READER_PASSWORD":
            validate_reader_password(reader_password or "")
        elif not reader_password or len(reader_password) < 16:
            raise ValueError(f"The local {key} setting is incomplete")
        path = private / name
        if path.is_symlink():
            raise ValueError("A local reader password path must not be a symbolic link")
        if path.is_dir():
            raise ValueError("A local reader password path is a directory. Remove the bad mount path before setup")
        paths.append(path)
    return tuple(paths)


def _ensure_reader_file(path: Path) -> None:
    if path.is_symlink():
        raise ValueError("A local reader password path must not be a symbolic link")
    if path.is_dir():
        raise ValueError("A local reader password path is a directory. Remove the bad mount path before setup")
    if path.is_file():
        if os.name == "posix":
            path.chmod(0o600)
        return
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        os.close(descriptor)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
