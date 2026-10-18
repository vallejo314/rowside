from pathlib import Path

import pytest

from rowside.runtime_environment import load_environment, runtime_path


def test_explicit_profile_excludes_ambient_credentials_and_old_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("SLACK_CLIENT_SECRET=default-secret\n", encoding="utf-8")
    profile = tmp_path / "new.env"
    profile.write_text("SLACK_BOT_TOKEN=xoxb-new\nROWSIDE_API_PORT=8440\nPATH=profile-path\n", encoding="utf-8")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-old")
    monkeypatch.setenv("SLACK_CLIENT_SECRET", "ambient-secret")
    monkeypatch.setenv("SLACK_APP_TOKEN", "old-app-token")
    monkeypatch.setenv("ROWSIDE_PRIVATE_FILE_ROOT", "old-cache")
    monkeypatch.setenv("SPV_OAUTH_DATABASE", "old-oauth.sqlite3")
    monkeypatch.setenv("PATH", "process-path")

    env = load_environment(tmp_path, profile)

    assert env["SLACK_BOT_TOKEN"] == "xoxb-new"
    assert env["ROWSIDE_API_PORT"] == "8440"
    assert env["PATH"] == "process-path"
    assert "SLACK_CLIENT_SECRET" not in env
    assert "SLACK_APP_TOKEN" not in env
    assert "ROWSIDE_PRIVATE_FILE_ROOT" not in env
    assert "SPV_OAUTH_DATABASE" not in env


def test_missing_explicit_profile_never_falls_back_to_default(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("SLACK_BOT_TOKEN=xoxb-old\n", encoding="utf-8")
    with pytest.raises(ValueError, match="does not exist"):
        load_environment(tmp_path, Path("missing.env"))


def test_default_environment_keeps_process_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("ROWSIDE_API_PORT=8440\nROWSIDE_SUPERVISOR_PORT=8441\n", encoding="utf-8")
    monkeypatch.setenv("ROWSIDE_API_PORT", "8450")
    monkeypatch.delenv("ROWSIDE_SUPERVISOR_PORT", raising=False)

    env = load_environment(tmp_path)

    assert env["ROWSIDE_API_PORT"] == "8450"
    assert env["ROWSIDE_SUPERVISOR_PORT"] == "8441"


def test_profile_cannot_interpolate_ambient_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SLACK_CLIENT_SECRET", "ambient-secret")
    profile = tmp_path / "new.env"
    profile.write_text("SLACK_CLIENT_SECRET=${SLACK_CLIENT_SECRET}\n", encoding="utf-8")

    assert load_environment(tmp_path, profile)["SLACK_CLIENT_SECRET"] == "${SLACK_CLIENT_SECRET}"


def test_obsolete_profile_keys_fail_without_echoing_values(tmp_path: Path) -> None:
    profile = tmp_path / "old.env"
    profile.write_text("SPV_SUPERVISOR_API_TOKEN=secret-value\n", encoding="utf-8")
    with pytest.raises(ValueError, match="ROWSIDE_") as error:
        load_environment(tmp_path, profile)
    assert "secret-value" not in str(error.value)


def test_relative_runtime_paths_follow_the_checkout(tmp_path: Path) -> None:
    assert runtime_path(tmp_path, {"STATE": "custom/state"}, "STATE", "unused") == tmp_path / "custom/state"
    assert runtime_path(tmp_path, {}, "STATE", "data/rowside/state") == tmp_path / "data/rowside/state"
