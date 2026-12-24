"""Check that both hosted processes load only operator-granted DB sources."""

import json
import traceback
from pathlib import Path
from typing import Any

import pytest

from rowside.hosted.app import create_hosted_app
from rowside.hosted.config import HostedPilotConfig
from rowside.worker.container.runtime import DEFAULT_STARROCKS_WORKER_IMAGE
from rowside.worker.db_supervisor import DatabaseWorkerSupervisor
from rowside.worker.supervisor import entrypoint as supervisor_entrypoint
from tests.factories.hosted_config import HostedPilotConfigFactory


def test_hosted_app_loads_explicit_database_resources(tmp_path: Path) -> None:
    registry_path = _write_registry(tmp_path)
    app = create_hosted_app(_hosted_config(tmp_path, registry_path))

    assert [item.id for item in app.state.db_resources.allowed("T123", "U123")] == ["demo-analytics"]
    assert app.state.db_resources.allowed("T123", "U999") == ()


def test_hosted_app_rejects_wrong_resource_team(tmp_path: Path) -> None:
    registry_path = _write_registry(tmp_path, team_id="T999")

    with pytest.raises(ValueError, match="different Slack team"):
        create_hosted_app(_hosted_config(tmp_path, registry_path))


def test_supervisor_loads_the_same_registry_without_slack_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry_path = _write_registry(tmp_path)
    monkeypatch.setattr(supervisor_entrypoint, "ROOT", tmp_path)
    monkeypatch.setenv("ROWSIDE_SUPERVISOR_API_TOKEN", "s" * 32)
    monkeypatch.setenv("ROWSIDE_PRIVATE_FILE_ROOT", str(tmp_path / "files"))
    monkeypatch.setenv("ROWSIDE_DB_RESOURCES_FILE", str(registry_path))

    app = supervisor_entrypoint.create_app_from_env()

    assert [item.id for item in app.state.db_resources.allowed("T123", "U123")] == ["demo-analytics"]


@pytest.mark.parametrize(
    ("env_value", "expected"),
    [
        (None, DEFAULT_STARROCKS_WORKER_IMAGE),
        ("ghcr.io/example/rowside-starrocks-worker:v1.0.0", "ghcr.io/example/rowside-starrocks-worker:v1.0.0"),
    ],
    ids=["default", "override"],
)
def test_supervisor_entrypoint_wires_starrocks_worker_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env_value: str | None, expected: str
) -> None:
    captured: dict[str, Any] = {}

    def record_supervisor(*args: Any, **kwargs: Any) -> DatabaseWorkerSupervisor:
        captured.update(kwargs)
        return DatabaseWorkerSupervisor(*args, **kwargs)

    monkeypatch.setattr(supervisor_entrypoint, "ROOT", tmp_path)
    monkeypatch.setattr(supervisor_entrypoint, "DatabaseWorkerSupervisor", record_supervisor)
    monkeypatch.setenv("ROWSIDE_SUPERVISOR_API_TOKEN", "s" * 32)
    monkeypatch.setenv("ROWSIDE_PRIVATE_FILE_ROOT", str(tmp_path / "files"))
    monkeypatch.delenv("ROWSIDE_DB_RESOURCES_FILE", raising=False)
    if env_value is None:
        monkeypatch.delenv("ROWSIDE_STARROCKS_WORKER_IMAGE", raising=False)
    else:
        monkeypatch.setenv("ROWSIDE_STARROCKS_WORKER_IMAGE", env_value)

    supervisor_entrypoint.create_app_from_env()

    assert captured["starrocks_image"] == expected


@pytest.mark.parametrize("consumer", ["hosted", "supervisor"])
def test_startup_tracebacks_exclude_invalid_registry_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, consumer: str
) -> None:
    registry_path = _write_registry(tmp_path)
    registry_path.write_text('{"password": "LEAK"}', encoding="utf-8")
    monkeypatch.setattr(supervisor_entrypoint, "ROOT", tmp_path)
    monkeypatch.setenv("ROWSIDE_SUPERVISOR_API_TOKEN", "s" * 32)
    monkeypatch.setenv("ROWSIDE_PRIVATE_FILE_ROOT", str(tmp_path / "files"))
    monkeypatch.setenv("ROWSIDE_DB_RESOURCES_FILE", str(registry_path))

    with pytest.raises(ValueError) as error:
        if consumer == "hosted":
            create_hosted_app(_hosted_config(tmp_path, registry_path))
        else:
            supervisor_entrypoint.create_app_from_env()

    report = "".join(traceback.format_exception(error.value))
    assert "LEAK" not in report
    assert str(error.value) == "Configured database resource file is invalid"


def _hosted_config(root: Path, registry_path: Path) -> HostedPilotConfig:
    return HostedPilotConfigFactory.build(
        team_id="T123",
        oauth_database=root / "oauth.sqlite3",
        private_file_root=root / "private",
        db_resources_file=registry_path,
        workspace_root=root,
    )


def _write_registry(root: Path, *, team_id: str = "T123") -> Path:
    (root / "reader.secret").write_text("fictional", encoding="utf-8")
    registry_path = root / "resources.json"
    registry_path.write_text(
        json.dumps(
            {
                "resources": [
                    {
                        "id": "demo-analytics",
                        "label": "Demo Analytics",
                        "kind": "postgres",
                        "team_id": team_id,
                        "allowed_user_ids": ["U123"],
                        "host": "db",
                        "port": 5432,
                        "database": "rowside_demo",
                        "username": "rowside_reader",
                        "password_file": "reader.secret",
                        "docker_network": "rowside-pg-demo_database",
                        "transport": "isolated_local",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return registry_path
