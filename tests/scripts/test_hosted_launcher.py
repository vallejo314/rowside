"""Check that the local hosted launcher avoids URL-bearing access logs."""

import subprocess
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
            "ROWSIDE_SUPERVISOR_API_TOKEN": "private-internal",
            "ROWSIDE_PRIVATE_FILE_ROOT": "data/hosted-files",
        }
    )

    assert environment == {
        "PATH": "bin",
        "ROWSIDE_SUPERVISOR_API_TOKEN": "private-internal",
        "ROWSIDE_PRIVATE_FILE_ROOT": "data/hosted-files",
    }
