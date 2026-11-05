"""Prepare worker images, frontend tools, and local demo fixtures."""

import argparse
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from dotenv import dotenv_values

from rowside.demo.fixtures.orders import write_example_csv, write_example_json, write_example_parquet
from rowside.demo.fixtures.paths import (
    DEFAULT_CSV_FIXTURE_PATH,
    DEFAULT_FIXTURE_PATH,
    DEFAULT_JSON_FIXTURE_PATH,
    DEFAULT_XLSX_FIXTURE_PATH,
)
from rowside.demo.fixtures.workbook import write_example_workbook

ROOT = Path(__file__).resolve().parent.parent
WORKER_IMAGES = {
    "file": ("Dockerfile.worker", "rowside-worker:local"),
    "postgres": ("Dockerfile.pg-worker", "rowside-pg-worker:local"),
    "starrocks": ("Dockerfile.starrocks-worker", "rowside-starrocks-worker:local"),
}


def main(argv: list[str] | None = None) -> None:
    """Build the demo assets or one worker image.

    Args:
        argv: Optional CLI arguments. Uses process arguments when omitted.
    """
    parser = argparse.ArgumentParser(description="Prepare the local Rowside demos")
    parser.add_argument("--build-image", choices=tuple(WORKER_IMAGES))
    image = parser.parse_args(argv).build_image
    if image:
        _build_image(image)
        return
    npm = shutil.which("npm")
    if npm is None:
        raise RuntimeError("Pixi's Node.js environment is unavailable")
    _prepare_local_settings()
    for name in WORKER_IMAGES:
        _build_image(name)
    _run([npm, "--prefix", str(ROOT / "frontend"), "ci"])
    _run([npm, "--prefix", str(ROOT / "frontend"), "run", "browser:install"])
    _run([npm, "--prefix", str(ROOT / "frontend"), "run", "build"])
    for writer, path in (
        (write_example_parquet, DEFAULT_FIXTURE_PATH),
        (write_example_csv, DEFAULT_CSV_FIXTURE_PATH),
        (write_example_json, DEFAULT_JSON_FIXTURE_PATH),
        (write_example_workbook, DEFAULT_XLSX_FIXTURE_PATH),
    ):
        created = writer(ROOT / path)
        print(f"Created {created.relative_to(ROOT)}")


def _run(command: list[str]) -> None:
    subprocess.run(command, cwd=ROOT, check=True)


def _build_image(name: str) -> None:
    dockerfile, tag = WORKER_IMAGES[name]
    _run(["docker", "build", "--platform", "linux/amd64", "-f", dockerfile, "-t", tag, "."])


def _prepare_local_settings() -> None:
    """Prepare private settings before building images or starting Compose."""
    private = ROOT / ".tools"
    if private.is_symlink():
        raise ValueError("The local tools directory must not be a symbolic link")
    private.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix" and not os.access(private, os.R_OK | os.W_OK | os.X_OK):
        raise ValueError("The local .tools directory is not writable. Restore ownership before running setup-demo")
    if os.name == "posix":
        private.chmod(0o700)

    legacy, legacy_admin, migrated = _legacy_settings(private)
    target = ROOT / ".env"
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
    """Reject conflicting overrides before any private file is written."""
    if target.is_symlink():
        raise ValueError("The ignored .env path must not be a symbolic link")
    current = dotenv_values(target, interpolate=False)
    defaults = dotenv_values(ROOT / ".env.example", interpolate=False)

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
    descriptor, temporary = tempfile.mkstemp(prefix=".env-", dir=ROOT)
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
    defaults = dotenv_values(ROOT / ".env.example", interpolate=False)
    paths: list[Path] = []
    for key, name in (
        ("ROWSIDE_PG_READER_PASSWORD", "pg-demo-reader.secret"),
        ("ROWSIDE_STARROCKS_READER_PASSWORD", "starrocks-demo-reader.secret"),
    ):
        reader_password = os.environ.get(key) or values.get(key) or configured.get(key) or defaults.get(key)
        if not reader_password or len(reader_password) < 16:
            raise ValueError(f"The local {key} setting is incomplete")
        if key == "ROWSIDE_STARROCKS_READER_PASSWORD" and not re.fullmatch(r"[A-Za-z0-9_-]{16,}", reader_password):
            raise ValueError("The StarRocks reader password must use letters, digits, underscores, or hyphens")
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


if __name__ == "__main__":
    main()
