"""Check startup configuration errors without exposing private inputs."""

import traceback
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from rowside.hosted import entrypoint
from rowside.hosted.config import HostedPilotConfig


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("supervisor_api_token", "SUPERVISOR_LEAK", "supervisor_api_token"),
        ("viewer_signing_key", b"KEY_LEAK", "viewer_signing_key"),
        ("pending_export_mib", 1, "Pending export memory"),
    ],
)
def test_configuration_errors_hide_secret_inputs(tmp_path: Path, field: str, value: object, message: str) -> None:
    values = _config_values(tmp_path)
    values[field] = value
    with pytest.raises(ValidationError) as raised:
        HostedPilotConfig.model_validate(values)
    error = raised.value
    assert message in str(error)
    for rendered in (str(error), repr(error), "".join(traceback.format_exception(error))):
        assert "LEAK" not in rendered


@pytest.mark.parametrize("configured", [False, True])
def test_entrypoint_preserves_environment_values_and_path_defaults(
    tmp_path: Path, configured: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {
        "ROWSIDE_TEAM_ID": "T123",
        "SLACK_BOT_TOKEN": "bot-token",
        "SLACK_SIGNING_SECRET": "signing-secret",
        "SLACK_CLIENT_ID": "client",
        "SLACK_CLIENT_SECRET": "client-secret",
        "ROWSIDE_PUBLIC_ORIGIN": "https://viewer.example.com",
        "ROWSIDE_VIEWER_SIGNING_KEY_HEX": (b"v" * 32).hex(),
        "ROWSIDE_SUPERVISOR_URL": "http://127.0.0.1:8010",
        "ROWSIDE_SUPERVISOR_API_TOKEN": "s" * 32,
    }
    if configured:
        env.update(
            {
                "ROWSIDE_OAUTH_DATABASE": "custom/oauth.db",
                "ROWSIDE_PRIVATE_FILE_ROOT": "custom/files",
                "ROWSIDE_STATE_DIRECTORY": "custom/state",
                "ROWSIDE_FRONTEND_DIST": "custom/frontend",
                "ROWSIDE_DB_RESOURCES_FILE": "custom/resources.json",
                "ROWSIDE_PENDING_EXPORT_MIB": "96",
                "ROWSIDE_MAX_EXPORT_MIB": "16",
            }
        )
    calls: list[tuple[HostedPilotConfig, Path]] = []
    app = FastAPI()

    def create(config: HostedPilotConfig, *, frontend_dist: Path) -> FastAPI:
        calls.append((config, frontend_dist))
        return app

    monkeypatch.setattr(entrypoint, "os", SimpleNamespace(environ=env))
    monkeypatch.setattr(entrypoint, "ROOT", tmp_path)
    monkeypatch.setattr(entrypoint, "configure_console_logging", lambda _service: None)
    monkeypatch.setattr(entrypoint, "create_hosted_app", create)
    assert entrypoint.create_app_from_env() is app
    config, dist = calls[0]
    assert config.team_id == "T123"
    assert config.bot_token.get_secret_value() == "bot-token"
    assert config.signing_secret.get_secret_value() == "signing-secret"
    assert config.client_id == "client"
    assert config.client_secret.get_secret_value() == "client-secret"
    assert config.viewer_signing_key.get_secret_value() == b"v" * 32
    assert config.supervisor_api_token.get_secret_value() == "s" * 32
    assert config.workspace_root == tmp_path
    assert config.oauth_database == Path("custom/oauth.db" if configured else "data/rowside/oauth.sqlite3")
    assert config.private_file_root == Path("custom/files" if configured else "data/rowside/private-files")
    assert config.state_directory == Path("custom/state" if configured else "data/rowside/viewer-state")
    assert dist == Path("custom/frontend" if configured else "frontend/dist")
    assert config.db_resources_file == (Path("custom/resources.json") if configured else None)
    assert config.pending_export_mib == (96 if configured else 64)
    assert config.worker_limits.max_export_mib == (16 if configured else 32)


def _config_values(tmp_path: Path) -> dict[str, object]:
    return {
        "team_id": "T123",
        "bot_token": "BOT_LEAK",
        "signing_secret": "SIGNING_LEAK",
        "client_id": "client",
        "client_secret": "CLIENT_LEAK",
        "viewer_origin": "https://viewer.example.com",
        "viewer_signing_key": b"KEY_LEAK" + b"x" * 32,
        "oauth_database": tmp_path / "oauth.sqlite3",
        "private_file_root": tmp_path / "files",
        "supervisor_url": "http://127.0.0.1:8010",
        "supervisor_api_token": "SUPERVISOR_LEAK" + "x" * 32,
    }
