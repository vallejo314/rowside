"""Check disposable-project ownership and transport without starting Docker."""

import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from tests.worker import starrocks_project
from tests.worker.starrocks_project import StarRocksProject


def test_start_waits_for_compose_health_before_bootstrap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = StarRocksProject(tmp_path, tmp_path / "reader.secret")
    actions: list[tuple[str, ...]] = []
    monkeypatch.setattr(StarRocksProject, "compose", lambda _self, *args: actions.append(args))
    monkeypatch.setattr(starrocks_project, "prepare_database", lambda _query, _secret: actions.append(("bootstrap",)))
    monkeypatch.setattr(StarRocksProject, "check", lambda _self: actions.append(("check",)))

    project.start()

    assert actions == [
        ("config", "--quiet"),
        ("up", "--detach", "--wait", "--wait-timeout", "240"),
        ("bootstrap",),
        ("check",),
    ]
    assert project.reader_secret.read_text(encoding="utf-8") == project.reader_password + "\n"


def test_start_refuses_to_replace_an_existing_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = tmp_path / "reader.secret"
    secret.write_text("existing-secret\n", encoding="utf-8")
    project = StarRocksProject(tmp_path, secret)
    compose = Mock()
    monkeypatch.setattr(StarRocksProject, "compose", compose)

    with pytest.raises(FileExistsError):
        project.start()

    compose.assert_not_called()
    assert secret.read_text(encoding="utf-8") == "existing-secret\n"


def test_compose_commands_use_each_projects_identity_and_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = StarRocksProject(tmp_path / "first", tmp_path / "first.secret")
    second = StarRocksProject(tmp_path / "second", tmp_path / "second.secret")
    run = Mock(return_value=subprocess.CompletedProcess([], 0, b"", b""))
    monkeypatch.setattr(subprocess, "run", run)

    first.compose("ps", "-q", "starrocks")
    second.compose("down")

    assert first.name != second.name
    for project, invocation in zip((first, second), run.call_args_list, strict=True):
        assert project.name.startswith("rowside-sr-it-")
        assert invocation.args[0][:6] == [
            "docker",
            "compose",
            "--project-name",
            project.name,
            "--file",
            str(project.root / "sql/starrocks_demo/compose.yaml"),
        ]
        assert invocation.kwargs["cwd"] == project.root
        assert invocation.kwargs["check"] is True
        assert project.network_name == f"{project.name}_database"


def test_reader_password_is_sent_only_through_stdin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = StarRocksProject(tmp_path, tmp_path / "reader.secret")
    run = Mock(return_value=subprocess.CompletedProcess([], 0, b"240\n", b""))
    monkeypatch.setattr(subprocess, "run", run)

    result = project.reader_query("reader-private", "SELECT count(*) FROM rowside_demo.orders;")

    assert result.stdout == b"240\n"
    invocation = run.call_args
    assert all("reader-private" not in part for part in invocation.args[0])
    assert invocation.kwargs["input"] == b"reader-private\nSELECT count(*) FROM rowside_demo.orders;\n"
    assert invocation.kwargs["check"] is False


def test_reader_check_rejects_a_table_name_mistaken_for_access_denial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = StarRocksProject(tmp_path, tmp_path / "reader.secret")

    def reader_query(_self: StarRocksProject, _password: str, statement: str) -> subprocess.CompletedProcess[bytes]:
        if statement.startswith("SELECT count"):
            return subprocess.CompletedProcess([], 0, b"240\n", b"")
        if statement.startswith("CREATE"):
            return subprocess.CompletedProcess([], 1, b"", b"Table 'denied' already exists")
        if statement.startswith("SELECT *"):
            return subprocess.CompletedProcess([], 1, b"", b"Access denied")
        return subprocess.CompletedProcess([], 0, b"StarRocks", b"")

    monkeypatch.setattr(StarRocksProject, "_check_network", lambda _self: None)
    monkeypatch.setattr(starrocks_project, "is_starrocks_fingerprint", lambda *_args: True)
    monkeypatch.setattr(StarRocksProject, "reader_query", reader_query)

    with pytest.raises(ValueError, match="write privileges"):
        project.check()
