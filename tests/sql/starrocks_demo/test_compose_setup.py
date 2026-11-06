"""Verify the Compose entry point withholds credentials when access checks fail."""

import subprocess
from pathlib import Path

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
