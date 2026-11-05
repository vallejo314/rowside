"""Keep direct Compose seeding aligned with the disposable integration fixture."""

import subprocess
from pathlib import Path

import pytest

from sql.starrocks_demo import compose_setup, manage


def test_compose_seed_matches_the_integration_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    inserts: list[str] = []

    def query(statement: str) -> subprocess.CompletedProcess[bytes]:
        if statement.startswith("INSERT INTO rowside_demo.orders"):
            inserts.append(statement)
        count = b"0\n" if statement.startswith("SELECT count(*)") else b""
        return subprocess.CompletedProcess([], 0, stdout=count)

    monkeypatch.setattr(manage, "_admin_query", query)
    manage._bootstrap("reader-password")

    assert inserts == [compose_setup._fixture_insert()]
    assert inserts[0].count("parse_json(") == 240


def test_compose_setup_refuses_broad_reader_access(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(compose_setup, "READER_SECRET", tmp_path / "reader.secret")
    monkeypatch.setenv("ROWSIDE_STARROCKS_READER_PASSWORD", "reader-password-for-local-tests")
    monkeypatch.setattr(compose_setup, "_run", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        compose_setup,
        "_query",
        lambda _statement: subprocess.CompletedProcess([], 0, stdout=b"240\n"),
    )
    monkeypatch.setattr(
        compose_setup,
        "_reader_query",
        lambda _password, _statement: subprocess.CompletedProcess([], 0, stdout=b"240\n"),
    )

    with pytest.raises(RuntimeError, match="broader access"):
        compose_setup.main()

    assert not (tmp_path / "reader.secret").exists()
