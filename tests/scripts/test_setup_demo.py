"""Check setup commands and fixture generation without running npm."""

import shutil
from pathlib import Path

import pytest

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
