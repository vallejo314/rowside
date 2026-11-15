"""Keep disposable PostgreSQL resources owned even when startup fails."""

import subprocess
from pathlib import Path

import pytest

from tests.worker import test_pg_integration as integration


def test_failed_compose_start_still_tears_down_its_disposable_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []
    failure = subprocess.CalledProcessError(1, ["docker", "compose", "up"])

    def run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        commands.append(command)
        if command[-3:] == ["up", "--detach", "--wait"]:
            raise failure
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError) as raised:
        integration.test_real_postgres_worker(tmp_path, monkeypatch)

    assert raised.value is failure
    assert len(commands) == 2
    startup, cleanup = commands
    assert startup[:3] == ["docker", "compose", "--project-name"]
    assert startup[3].startswith("rowside-pg-test-")
    assert cleanup[:6] == startup[:6]
    assert cleanup[6:] == ["down", "--volumes"]
