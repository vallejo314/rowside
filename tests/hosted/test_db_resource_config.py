"""Check that both hosted processes load only operator-granted DB sources."""

import json
from pathlib import Path

import pytest
from pydantic import SecretBytes, SecretStr

from rowside.hosted.app import create_hosted_app
from rowside.hosted.config import HostedPilotConfig
from rowside.worker.supervisor import entrypoint as supervisor_entrypoint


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


def _hosted_config(root: Path, registry_path: Path) -> HostedPilotConfig:
    return HostedPilotConfig(
        team_id="T123",
        bot_token=SecretStr("xoxb-test"),
        signing_secret=SecretStr("test signing secret"),
        client_id="test-client-id",
        client_secret=SecretStr("test-client-secret"),
        viewer_origin="https://viewer.example.com",
        viewer_signing_key=SecretBytes(b"v" * 32),
        oauth_database=root / "oauth.sqlite3",
        private_file_root=root / "private",
        supervisor_url="http://127.0.0.1:9009",
        supervisor_api_token=SecretStr("s" * 32),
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
