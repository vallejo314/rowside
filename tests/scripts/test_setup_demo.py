"""Check setup commands and fixture generation without running npm."""

import os
import shutil
import stat
from pathlib import Path

import pytest
from dotenv import dotenv_values

from rowside.demo.fixtures.paths import (
    DEFAULT_CSV_FIXTURE_PATH,
    DEFAULT_FIXTURE_PATH,
    DEFAULT_JSON_FIXTURE_PATH,
    DEFAULT_XLSX_FIXTURE_PATH,
)
from scripts import setup_demo


def test_setup_installs_frontend_tools_and_writes_all_fixtures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []
    monkeypatch.setattr(setup_demo, "ROOT", tmp_path)
    monkeypatch.setattr(shutil, "which", lambda _name: "npm.cmd")
    monkeypatch.setattr(setup_demo, "_run", commands.append)
    (tmp_path / ".env.example").write_text(
        "ROWSIDE_PG_READER_PASSWORD=rowside-local-reader-password\n"
        "ROWSIDE_STARROCKS_READER_PASSWORD=rowside-local-starrocks-password\n",
        encoding="utf-8",
    )

    setup_demo.main([])

    assert commands == [
        ["docker", "build", "--platform", "linux/amd64", "-f", "Dockerfile.worker", "-t", "rowside-worker:local", "."],
        [
            "docker",
            "build",
            "--platform",
            "linux/amd64",
            "-f",
            "Dockerfile.pg-worker",
            "-t",
            "rowside-pg-worker:local",
            ".",
        ],
        [
            "docker",
            "build",
            "--platform",
            "linux/amd64",
            "-f",
            "Dockerfile.starrocks-worker",
            "-t",
            "rowside-starrocks-worker:local",
            ".",
        ],
        ["npm.cmd", "--prefix", str(tmp_path / "frontend"), "ci"],
        ["npm.cmd", "--prefix", str(tmp_path / "frontend"), "run", "browser:install"],
        ["npm.cmd", "--prefix", str(tmp_path / "frontend"), "run", "build"],
    ]
    for path in (
        DEFAULT_FIXTURE_PATH,
        DEFAULT_CSV_FIXTURE_PATH,
        DEFAULT_JSON_FIXTURE_PATH,
        DEFAULT_XLSX_FIXTURE_PATH,
    ):
        assert (tmp_path / path).stat().st_size > 0
    assert (tmp_path / ".tools" / "pg-demo-reader.secret").is_file()
    assert (tmp_path / ".tools" / "starrocks-demo-reader.secret").is_file()


def test_setup_rejects_invalid_settings_before_building_images(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_demo, "ROOT", tmp_path)
    monkeypatch.setattr(shutil, "which", lambda _name: "npm.cmd")
    commands: list[list[str]] = []
    monkeypatch.setattr(setup_demo, "_run", commands.append)
    (tmp_path / ".env.example").write_text(
        "ROWSIDE_PG_READER_PASSWORD=rowside-local-reader-password\n"
        "ROWSIDE_STARROCKS_READER_PASSWORD=rowside-local-starrocks-password\n",
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("ROWSIDE_STARROCKS_READER_PASSWORD=invalid!password\n", encoding="utf-8")
    original = (tmp_path / ".env").read_bytes()

    with pytest.raises(ValueError, match="StarRocks reader password"):
        setup_demo.main([])

    assert commands == []
    assert (tmp_path / ".env").read_bytes() == original
    assert not (tmp_path / ".tools" / "pg-demo-reader.secret").exists()


def test_worker_build_for_check_does_not_require_demo_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_demo, "ROOT", tmp_path)
    commands: list[list[str]] = []
    monkeypatch.setattr(setup_demo, "_run", commands.append)

    setup_demo.main(["--build-image", "file"])

    assert commands == [
        ["docker", "build", "--platform", "linux/amd64", "-f", "Dockerfile.worker", "-t", "rowside-worker:local", "."]
    ]
    assert not (tmp_path / ".env").exists()


def test_setup_migrates_legacy_passwords_without_printing_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(setup_demo, "ROOT", tmp_path)
    private = tmp_path / ".tools"
    private.mkdir()
    admin = "old-admin-password-with-32-characters"
    reader = "old-reader-password-with-32-characters"
    starrocks = "old-starrocks-password-with-32-characters"
    (private / "pg-demo.env").write_text(
        f"ROWSIDE_PG_ADMIN_PASSWORD={admin}\nROWSIDE_PG_READER_PASSWORD={reader}\n", encoding="utf-8"
    )
    (private / "starrocks-demo-reader.secret").write_text(starrocks + "\n", encoding="utf-8")
    (tmp_path / ".env.example").write_text("ROWSIDE_PG_ADMIN_PASSWORD=rowside-local-admin-password\n", encoding="utf-8")
    (tmp_path / ".env").write_text(
        "ROWSIDE_PG_ADMIN_PASSWORD=rowside-local-admin-password\nROWSIDE_LOCAL_UID=1000\nROWSIDE_LOCAL_GID=1000\n",
        encoding="utf-8",
    )

    setup_demo._prepare_local_settings()

    settings = dotenv_values(tmp_path / ".env", interpolate=False)
    assert settings["ROWSIDE_PG_ADMIN_PASSWORD"] == admin
    assert settings["ROWSIDE_PG_READER_PASSWORD"] == reader
    assert settings["ROWSIDE_STARROCKS_READER_PASSWORD"] == starrocks
    assert settings["ROWSIDE_LOCAL_UID"] and settings["ROWSIDE_LOCAL_UID"].isdigit()
    assert settings["ROWSIDE_LOCAL_GID"] and settings["ROWSIDE_LOCAL_GID"].isdigit()
    if os.name == "nt":
        assert settings["ROWSIDE_LOCAL_UID"] == "0"
        assert settings["ROWSIDE_LOCAL_GID"] == "0"
    assert all(value not in capsys.readouterr().out for value in (admin, reader, starrocks))
    assert (private / ".compose-migrated").is_file()
    first = (tmp_path / ".env").read_bytes()
    setup_demo._prepare_local_settings()
    assert (tmp_path / ".env").read_bytes() == first
    newer_reader = "new-reader-password-with-32-characters"
    newer_starrocks = "new-starrocks-password-with-32-characters"
    (tmp_path / ".env").write_text(
        first.decode("utf-8").replace(reader, newer_reader).replace(starrocks, newer_starrocks), encoding="utf-8"
    )
    setup_demo._prepare_local_settings()
    assert dotenv_values(tmp_path / ".env", interpolate=False)["ROWSIDE_PG_READER_PASSWORD"] == newer_reader
    assert (private / "pg-demo-reader.secret").read_text(encoding="utf-8") == ""
    assert (private / "starrocks-demo-reader.secret").read_text(encoding="utf-8") == starrocks + "\n"


def test_setup_rejects_conflicting_personal_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_demo, "ROOT", tmp_path)
    private = tmp_path / ".tools"
    private.mkdir()
    (private / "pg-demo.env").write_text(
        "ROWSIDE_PG_ADMIN_PASSWORD=old-admin-password-with-32-characters\n"
        "ROWSIDE_PG_READER_PASSWORD=old-reader-password-with-32-characters\n",
        encoding="utf-8",
    )
    personal = "ROWSIDE_PG_ADMIN_PASSWORD=personal-password\n"
    (tmp_path / ".env").write_text(personal, encoding="utf-8")

    with pytest.raises(ValueError, match="ROWSIDE_PG_ADMIN_PASSWORD"):
        setup_demo._prepare_local_settings()

    assert (tmp_path / ".env").read_text(encoding="utf-8") == personal


def test_setup_quotes_a_legacy_password_with_comment_characters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup_demo, "ROOT", tmp_path)
    private = tmp_path / ".tools"
    private.mkdir()
    admin = "old-admin-password-with-a-space #and-comment"
    (private / "pg-demo.env").write_text(
        f'ROWSIDE_PG_ADMIN_PASSWORD="{admin}"\nROWSIDE_PG_READER_PASSWORD=old-reader-password-with-32-characters\n',
        encoding="utf-8",
    )
    (tmp_path / ".env.example").write_text(
        "ROWSIDE_PG_READER_PASSWORD=rowside-local-reader-password\n"
        "ROWSIDE_STARROCKS_READER_PASSWORD=rowside-local-starrocks-password\n",
        encoding="utf-8",
    )

    setup_demo._prepare_local_settings()

    assert dotenv_values(tmp_path / ".env", interpolate=False)["ROWSIDE_PG_ADMIN_PASSWORD"] == admin
    assert (tmp_path / ".env").read_text(encoding="utf-8").splitlines()[0].startswith("ROWSIDE_PG_ADMIN_PASSWORD='")


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes are not enforced on Windows")
def test_setup_tightens_existing_private_file_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_demo, "ROOT", tmp_path)
    private = tmp_path / ".tools"
    private.mkdir(mode=0o755)
    old_pg = private / "pg-demo.env"
    old_pg.write_text(
        "ROWSIDE_PG_ADMIN_PASSWORD=old-admin-password-with-32-characters\n"
        "ROWSIDE_PG_READER_PASSWORD=old-reader-password-with-32-characters\n",
        encoding="utf-8",
    )
    old_pg.chmod(0o644)
    (tmp_path / ".env.example").write_text(
        "ROWSIDE_PG_READER_PASSWORD=rowside-local-reader-password\n"
        "ROWSIDE_STARROCKS_READER_PASSWORD=rowside-local-starrocks-password\n",
        encoding="utf-8",
    )

    setup_demo._prepare_local_settings()

    assert stat.S_IMODE(private.stat().st_mode) == 0o700
    assert stat.S_IMODE(old_pg.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600


def test_setup_rejects_exported_legacy_admin_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_demo, "ROOT", tmp_path)
    private = tmp_path / ".tools"
    private.mkdir()
    (private / "pg-demo.env").write_text(
        "ROWSIDE_PG_ADMIN_PASSWORD=old-admin-password-with-32-characters\n"
        "ROWSIDE_PG_READER_PASSWORD=old-reader-password-with-32-characters\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ROWSIDE_PG_ADMIN_PASSWORD", "different-exported-password")

    with pytest.raises(ValueError, match="exported ROWSIDE_PG_ADMIN_PASSWORD"):
        setup_demo._prepare_local_settings()

    assert not (tmp_path / ".env").exists()


def test_setup_rejects_reader_directory_created_by_bad_mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_demo, "ROOT", tmp_path)
    private = tmp_path / ".tools"
    private.mkdir()
    (private / "pg-demo-reader.secret").mkdir()
    (tmp_path / ".env.example").write_text(
        "ROWSIDE_PG_READER_PASSWORD=rowside-local-reader-password\n"
        "ROWSIDE_STARROCKS_READER_PASSWORD=rowside-local-starrocks-password\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="password path is a directory"):
        setup_demo._prepare_local_settings()
    assert not (tmp_path / ".env").exists()


def test_setup_rejects_starrocks_password_the_sidecar_cannot_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup_demo, "ROOT", tmp_path)
    (tmp_path / ".env.example").write_text(
        "ROWSIDE_PG_READER_PASSWORD=rowside-local-reader-password\n"
        "ROWSIDE_STARROCKS_READER_PASSWORD=rowside-local-starrocks-password\n",
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("ROWSIDE_STARROCKS_READER_PASSWORD=unsupported!punctuation\n", encoding="utf-8")

    with pytest.raises(ValueError, match="letters, digits"):
        setup_demo._prepare_local_settings()

    assert not (tmp_path / ".tools" / "starrocks-demo-reader.secret").exists()
