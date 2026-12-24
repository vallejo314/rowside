"""Check that the local hosted launcher avoids URL-bearing access logs."""

import json
import subprocess
import sys
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest

from scripts import hosted_demo


def test_uvicorn_services_bind_loopback_without_access_logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], Path, dict[str, str]]] = []

    def record_spawn(command: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.Popen[bytes]:
        calls.append((command, cwd, env))
        return cast(subprocess.Popen[bytes], Mock())

    monkeypatch.setattr(hosted_demo, "ROOT", tmp_path)
    monkeypatch.setattr(hosted_demo, "spawn", record_spawn)

    hosted_demo._start_service("example:app", 8010, {"TEST": "value"})

    command, cwd, env = calls[0]
    assert command[3:7] == ["example:app", "--factory", "--host", "127.0.0.1"]
    assert command[7:9] == ["--port", "8010"]
    assert "--no-access-log" in command
    assert cwd == tmp_path
    assert env == {"TEST": "value"}


def test_launcher_requires_public_https_origin_before_starting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hosted_demo, "ROOT", tmp_path)
    (tmp_path / ".env").write_text(
        "SLACK_BOT_TOKEN=xoxb-test\n"
        "SLACK_SIGNING_SECRET=secret\n"
        "SLACK_CLIENT_ID=client-id\n"
        "SLACK_CLIENT_SECRET=client-secret\n",
        encoding="utf-8",
    )
    for name in (
        "SLACK_BOT_TOKEN",
        "SLACK_SIGNING_SECRET",
        "SLACK_CLIENT_ID",
        "SLACK_CLIENT_SECRET",
        "ROWSIDE_PUBLIC_ORIGIN",
    ):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(ValueError, match="ROWSIDE_PUBLIC_ORIGIN"):
        hosted_demo._environment()


def test_supervisor_process_receives_no_slack_or_viewer_secret() -> None:
    environment = hosted_demo._supervisor_environment(
        {
            "PATH": "bin",
            "SLACK_BOT_TOKEN": "xoxb-private",
            "SLACK_CLIENT_SECRET": "private-client",
            "ROWSIDE_VIEWER_SIGNING_KEY_HEX": "private-signing-key",
            "ROWSIDE_DB_RESOURCES_FILE": "private-resource-registry.json",
            "ROWSIDE_PG_ADMIN_PASSWORD": "admin-private",
            "ROWSIDE_PG_READER_PASSWORD": "reader-private",
            "ROWSIDE_SUPERVISOR_API_TOKEN": "private-internal",
            "ROWSIDE_PRIVATE_FILE_ROOT": "data/hosted-files",
            "ROWSIDE_WORKER_IMAGE": "custom/file:test",
            "ROWSIDE_PG_WORKER_IMAGE": "custom/postgres:test",
            "ROWSIDE_STARROCKS_WORKER_IMAGE": "custom/starrocks:test",
        }
    )

    assert environment == {
        "PATH": "bin",
        "ROWSIDE_SUPERVISOR_API_TOKEN": "private-internal",
        "ROWSIDE_PRIVATE_FILE_ROOT": "data/hosted-files",
        "ROWSIDE_DB_RESOURCES_FILE": "private-resource-registry.json",
        "ROWSIDE_WORKER_IMAGE": "custom/file:test",
        "ROWSIDE_PG_WORKER_IMAGE": "custom/postgres:test",
        "ROWSIDE_STARROCKS_WORKER_IMAGE": "custom/starrocks:test",
    }


def test_default_profile_finds_local_db_registry_without_leaking_into_explicit_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hosted_demo, "ROOT", tmp_path)
    monkeypatch.delenv("ROWSIDE_DB_RESOURCES_FILE", raising=False)
    local_registry = tmp_path / ".tools" / "db-resources.local.json"
    local_registry.parent.mkdir()
    local_registry.write_text('{"resources": []}', encoding="utf-8")
    explicit = tmp_path / ".tools" / "alternate.env"
    explicit.write_text("ROWSIDE_PUBLIC_ORIGIN=https://viewer.example.com\n", encoding="utf-8")

    local = hosted_demo._environment(require_credentials=False)
    isolated = hosted_demo._environment(explicit, require_credentials=False)

    assert local["ROWSIDE_DB_RESOURCES_FILE"] == str(local_registry)
    assert "ROWSIDE_DB_RESOURCES_FILE" not in isolated


def test_dry_run_reports_isolated_paths_without_network_or_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = tmp_path / "rowside.env"
    profile.write_text(
        "ROWSIDE_PUBLIC_ORIGIN=https://viewer.example.com\nROWSIDE_STATE_DIRECTORY=custom/state\n"
        "ROWSIDE_PG_WORKER_IMAGE=custom/postgres:test\n"
        "ROWSIDE_STARROCKS_WORKER_IMAGE=custom/starrocks:test\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(hosted_demo, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["hosted-demo", "--env-file", str(profile), "--dry-run"])
    monkeypatch.setattr(hosted_demo, "WebClient", lambda **kwargs: pytest.fail("Dry Run contacted Slack"))
    monkeypatch.setattr(hosted_demo, "spawn", lambda *args, **kwargs: pytest.fail("Dry Run started a service"))
    monkeypatch.setenv("SLACK_BOT_TOKEN", "old-secret")

    assert hosted_demo.main() == 0

    output = capsys.readouterr().out
    summary = json.loads(output)
    assert "old-secret" not in output
    assert "SLACK_BOT_TOKEN" in summary["missing_values"]
    assert summary["state_directory"] == str(tmp_path / "custom/state")
    assert summary["oauth_database"] == str(tmp_path / "data/rowside/oauth.sqlite3")
    assert summary["pg_worker_image"] == "custom/postgres:test"
    assert summary["starrocks_worker_image"] == "custom/starrocks:test"
    assert not (tmp_path / "data").exists()
    assert not (tmp_path / "custom").exists()


def test_selected_profile_honors_paths_and_gives_supervisor_the_same_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = tmp_path / "rowside.env"
    profile.write_text(
        "SLACK_BOT_TOKEN=xoxb-new\nSLACK_SIGNING_SECRET=new-signing\nSLACK_CLIENT_ID=new-id\n"
        "SLACK_CLIENT_SECRET=new-secret\nROWSIDE_PUBLIC_ORIGIN=https://viewer.example.com\n"
        "ROWSIDE_PRIVATE_FILE_ROOT=custom/files\nROWSIDE_OAUTH_DATABASE=custom/oauth/db.sqlite3\n"
        "ROWSIDE_STATE_DIRECTORY=custom/state\nROWSIDE_TEAM_ID=T123\n",
        encoding="utf-8",
    )
    dist = tmp_path / "frontend/dist"
    dist.mkdir(parents=True)
    (dist / "index.html").touch()
    monkeypatch.setattr(hosted_demo, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["hosted-demo", "--env-file", str(profile)])
    client = Mock()
    client.auth_test.return_value = {"team_id": "T123"}
    tokens: list[str] = []

    def make_client(token: str) -> Mock:
        tokens.append(token)
        return client

    monkeypatch.setattr(hosted_demo, "WebClient", make_client)
    launches: list[dict[str, str]] = []

    def start_service(factory: str, port: int, env: dict[str, str]) -> subprocess.Popen[bytes]:
        launches.append(env)
        process = Mock()
        process.poll.return_value = 0
        return cast(subprocess.Popen[bytes], process)

    monkeypatch.setattr(hosted_demo, "_start_service", start_service)
    monkeypatch.setattr(hosted_demo, "stop", lambda processes: None)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-old")

    assert hosted_demo.main() == 1

    assert tokens == ["xoxb-new"]
    supervisor, api = launches
    assert supervisor["ROWSIDE_PRIVATE_FILE_ROOT"] == api["ROWSIDE_PRIVATE_FILE_ROOT"] == str(tmp_path / "custom/files")
    assert api["ROWSIDE_OAUTH_DATABASE"] == str(tmp_path / "custom/oauth/db.sqlite3")
    assert api["ROWSIDE_STATE_DIRECTORY"] == str(tmp_path / "custom/state")
    assert "SLACK_BOT_TOKEN" not in supervisor
    assert "ROWSIDE_VIEWER_SIGNING_KEY_HEX" not in supervisor
    assert (tmp_path / "custom/oauth").is_dir()
