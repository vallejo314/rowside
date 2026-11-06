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


@pytest.mark.parametrize("probe", ["CREATE", "INSERT", "SELECT *"])
@pytest.mark.parametrize(
    ("returncode", "stderr"),
    [(0, b""), (1, b"Table 'denied' already exists"), (1, b"syntax error")],
    ids=["allowed", "table-name-is-not-a-denial", "unrelated-error"],
)
def test_reader_checks_require_access_denial(
    monkeypatch: pytest.MonkeyPatch, probe: str, returncode: int, stderr: bytes
) -> None:
    def reader_query(_password: str, statement: str) -> subprocess.CompletedProcess[bytes]:
        if statement.startswith("SELECT count"):
            return subprocess.CompletedProcess([], 0, b"240\n", b"")
        if statement.startswith(probe):
            return subprocess.CompletedProcess([], returncode, b"", stderr)
        return subprocess.CompletedProcess([], 1, b"", b"Access denied")

    monkeypatch.setattr(compose_setup, "_reader_query", reader_query)

    with pytest.raises(RuntimeError, match="broader access"):
        compose_setup._verify_reader("reader-password-for-tests")
