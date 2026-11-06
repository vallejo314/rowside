"""Verify the Compose entry point withholds credentials when access checks fail."""

import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from sql.starrocks_demo import compose_setup


def test_compose_setup_refuses_broad_reader_access(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(compose_setup, "READER_SECRET", tmp_path / "reader.secret")
    monkeypatch.setenv("ROWSIDE_STARROCKS_READER_PASSWORD", "reader-password-for-local-tests")
    monkeypatch.setattr(compose_setup, "prepare_database", lambda _query, _password: None)
    monkeypatch.setattr(
        compose_setup,
        "_reader_query",
        lambda _password, _statement: subprocess.CompletedProcess([], 0, stdout=b"240\n"),
    )

    with pytest.raises(RuntimeError, match="broader access"):
        compose_setup.main()

    assert not (tmp_path / "reader.secret").exists()


@pytest.mark.parametrize("password", ["a" * 15, "invalid!" * 4])
def test_invalid_password_changes_neither_database_nor_secret_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, password: str
) -> None:
    secret = tmp_path / "reader.secret"
    secret.write_text("existing-reader-password\n", encoding="utf-8")
    monkeypatch.setattr(compose_setup, "READER_SECRET", secret)
    monkeypatch.setenv("ROWSIDE_STARROCKS_READER_PASSWORD", password)
    prepare = Mock()
    monkeypatch.setattr(compose_setup, "prepare_database", prepare)

    with pytest.raises(ValueError, match="StarRocks reader password"):
        compose_setup.main()

    prepare.assert_not_called()
    assert secret.read_text(encoding="utf-8") == "existing-reader-password\n"
