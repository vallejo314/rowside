"""Check local settings migration and reader-file preparation in temporary checkouts."""

import os
import stat
from pathlib import Path

import pytest
from dotenv import dotenv_values

from scripts.demo_settings import prepare_local_settings


def test_settings_migrate_legacy_passwords_without_printing_them(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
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

    prepare_local_settings(tmp_path)

    settings = dotenv_values(tmp_path / ".env", interpolate=False)
    assert settings["ROWSIDE_PG_ADMIN_PASSWORD"] == admin
    assert settings["ROWSIDE_PG_READER_PASSWORD"] == reader
    assert settings["ROWSIDE_STARROCKS_READER_PASSWORD"] == starrocks
    assert settings["ROWSIDE_LOCAL_UID"] and settings["ROWSIDE_LOCAL_UID"].isdigit()
    assert settings["ROWSIDE_LOCAL_GID"] and settings["ROWSIDE_LOCAL_GID"].isdigit()
    if os.name == "nt":
        assert settings["ROWSIDE_LOCAL_UID"] == "0"
        assert settings["ROWSIDE_LOCAL_GID"] == "0"
    output = capsys.readouterr()
    assert all(value not in output.out + output.err for value in (admin, reader, starrocks))
    assert (private / ".compose-migrated").is_file()
    first = (tmp_path / ".env").read_bytes()
    prepare_local_settings(tmp_path)
    assert (tmp_path / ".env").read_bytes() == first
    newer_reader = "new-reader-password-with-32-characters"
    newer_starrocks = "new-starrocks-password-with-32-characters"
    (tmp_path / ".env").write_text(
        first.decode("utf-8").replace(reader, newer_reader).replace(starrocks, newer_starrocks), encoding="utf-8"
    )
    prepare_local_settings(tmp_path)
    rotated = dotenv_values(tmp_path / ".env", interpolate=False)
    assert rotated["ROWSIDE_PG_READER_PASSWORD"] == newer_reader
    assert rotated["ROWSIDE_STARROCKS_READER_PASSWORD"] == newer_starrocks
    assert (private / "pg-demo-reader.secret").read_text(encoding="utf-8") == ""
    assert (private / "starrocks-demo-reader.secret").read_text(encoding="utf-8") == starrocks + "\n"


def test_settings_use_the_checkout_outside_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    (checkout / ".env.example").write_text(
        "ROWSIDE_PG_READER_PASSWORD=rowside-local-reader-password\n"
        "ROWSIDE_STARROCKS_READER_PASSWORD=rowside-local-starrocks-password\n",
        encoding="utf-8",
    )

    prepare_local_settings(checkout)

    assert (checkout / ".env").is_file()
    for name in ("pg-demo-reader.secret", "starrocks-demo-reader.secret"):
        assert (checkout / ".tools" / name).read_bytes() == b""
    assert list(elsewhere.iterdir()) == []


def test_settings_reject_conflicting_personal_password(tmp_path: Path) -> None:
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
        prepare_local_settings(tmp_path)

    assert (tmp_path / ".env").read_text(encoding="utf-8") == personal


def test_settings_quote_a_legacy_password_with_comment_characters(tmp_path: Path) -> None:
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

    prepare_local_settings(tmp_path)

    assert dotenv_values(tmp_path / ".env", interpolate=False)["ROWSIDE_PG_ADMIN_PASSWORD"] == admin
    assert (tmp_path / ".env").read_text(encoding="utf-8").splitlines()[0].startswith("ROWSIDE_PG_ADMIN_PASSWORD='")


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes are not enforced on Windows")
def test_settings_tighten_existing_private_file_modes(tmp_path: Path) -> None:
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

    prepare_local_settings(tmp_path)

    assert stat.S_IMODE(private.stat().st_mode) == 0o700
    assert stat.S_IMODE(old_pg.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600


def test_settings_reject_exported_legacy_admin_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    private = tmp_path / ".tools"
    private.mkdir()
    (private / "pg-demo.env").write_text(
        "ROWSIDE_PG_ADMIN_PASSWORD=old-admin-password-with-32-characters\n"
        "ROWSIDE_PG_READER_PASSWORD=old-reader-password-with-32-characters\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ROWSIDE_PG_ADMIN_PASSWORD", "different-exported-password")

    with pytest.raises(ValueError, match="exported ROWSIDE_PG_ADMIN_PASSWORD"):
        prepare_local_settings(tmp_path)

    assert not (tmp_path / ".env").exists()


def test_settings_reject_reader_directory_created_by_bad_mount(tmp_path: Path) -> None:
    private = tmp_path / ".tools"
    private.mkdir()
    (private / "pg-demo-reader.secret").mkdir()
    (tmp_path / ".env.example").write_text(
        "ROWSIDE_PG_READER_PASSWORD=rowside-local-reader-password\n"
        "ROWSIDE_STARROCKS_READER_PASSWORD=rowside-local-starrocks-password\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="password path is a directory"):
        prepare_local_settings(tmp_path)
    assert not (tmp_path / ".env").exists()


def test_settings_reject_starrocks_password_the_sidecar_cannot_use(tmp_path: Path) -> None:
    (tmp_path / ".env.example").write_text(
        "ROWSIDE_PG_READER_PASSWORD=rowside-local-reader-password\n"
        "ROWSIDE_STARROCKS_READER_PASSWORD=rowside-local-starrocks-password\n",
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("ROWSIDE_STARROCKS_READER_PASSWORD=unsupported!punctuation\n", encoding="utf-8")

    with pytest.raises(ValueError, match="letters, digits"):
        prepare_local_settings(tmp_path)

    assert not (tmp_path / ".tools" / "starrocks-demo-reader.secret").exists()
