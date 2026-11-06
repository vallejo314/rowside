"""Check shared demo configuration without starting servers."""

import os
import shutil
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import web_demo


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    frontend = tmp_path / "frontend"
    entry = frontend / "node_modules" / "vite" / "bin" / "vite.js"
    entry.parent.mkdir(parents=True)
    entry.touch()
    monkeypatch.setattr(web_demo, "ROOT", tmp_path)
    monkeypatch.setattr(web_demo, "FRONTEND", frontend)
    monkeypatch.setattr(shutil, "which", lambda _name: "node")
    monkeypatch.setattr(web_demo, "stop", Mock())
    for name in ("ROWSIDE_DEMO_API_PORT", "ROWSIDE_DEMO_FRONTEND_PORT", "ROWSIDE_DEMO_FILE"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.mark.parametrize("server", ["api", "frontend", "both"])
@pytest.mark.parametrize(
    ("profile", "overrides", "ports"),
    [
        ("", {}, (8000, 5173)),
        ("ROWSIDE_DEMO_API_PORT=8100\nROWSIDE_DEMO_FRONTEND_PORT=5180\n", {}, (8100, 5180)),
        (
            "ROWSIDE_DEMO_API_PORT=8100\nROWSIDE_DEMO_FRONTEND_PORT=5180\n",
            {"ROWSIDE_DEMO_API_PORT": "8200", "ROWSIDE_DEMO_FRONTEND_PORT": "5190"},
            (8200, 5190),
        ),
    ],
    ids=["default-ports", "root-profile", "shell-overrides"],
)
def test_servers_receive_the_selected_environment(
    checkout: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    server: str,
    profile: str,
    overrides: dict[str, str],
    ports: tuple[int, int],
) -> None:
    (checkout / ".env").write_text(profile + "ROWSIDE_DEMO_FILE=data/test.csv\n", encoding="utf-8")
    for name, value in overrides.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", ["web-demo", server])
    spawn = Mock(return_value=Mock(poll=Mock(return_value=0)))
    monkeypatch.setattr(web_demo, "spawn", spawn)

    assert web_demo.main() == 1

    assert spawn.call_count == (2 if server == "both" else 1)
    for call in spawn.call_args_list:
        environment = call.kwargs["env"]
        assert environment["ROWSIDE_DEMO_API_PORT"] == str(ports[0])
        assert environment["ROWSIDE_DEMO_FRONTEND_PORT"] == str(ports[1])
        assert environment["ROWSIDE_DEMO_FILE"] == "data/test.csv"
        if call.kwargs["cwd"] == checkout:
            assert call.args[0][-2:] == ["--port", str(ports[0])]
        else:
            assert call.kwargs["cwd"] == checkout / "frontend"
    if server == "both":
        assert f"http://127.0.0.1:{ports[1]}/" in capsys.readouterr().out
    assert "ROWSIDE_DEMO_FILE" not in os.environ


@pytest.mark.parametrize(
    "profile",
    [
        "ROWSIDE_DEMO_API_PORT=invalid\n",
        "ROWSIDE_DEMO_FRONTEND_PORT=65536\n",
        "ROWSIDE_DEMO_API_PORT=8100\nROWSIDE_DEMO_FRONTEND_PORT=8100\n",
        "API_WEB_DEMO_PORT=8100\n",
    ],
    ids=["invalid-port", "out-of-range-port", "same-port", "legacy-setting"],
)
def test_invalid_profile_starts_no_servers(checkout: Path, monkeypatch: pytest.MonkeyPatch, profile: str) -> None:
    (checkout / ".env").write_text(profile, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["web-demo", "both"])
    spawn = Mock(return_value=Mock(poll=Mock(return_value=0)))
    monkeypatch.setattr(web_demo, "spawn", spawn)

    with pytest.raises(SystemExit, match="2"):
        web_demo.main()

    spawn.assert_not_called()


def test_api_restart_keeps_the_selected_environment(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (checkout / ".env").write_text("ROWSIDE_DEMO_API_PORT=8100\nROWSIDE_DEMO_FILE=data/test.csv\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["web-demo", "api"])
    spawn = Mock(side_effect=[Mock(poll=Mock(return_value=None)), Mock(poll=Mock(return_value=0))])
    monkeypatch.setattr(web_demo, "spawn", spawn)
    monkeypatch.setattr(web_demo, "_python_source_state", Mock(side_effect=[{}, {checkout / "src/app.py": 1}]))
    monkeypatch.setattr(time, "sleep", lambda _delay: None)

    assert web_demo.main() == 1

    assert spawn.call_count == 2
    initial, restarted = spawn.call_args_list
    assert initial.args == restarted.args
    assert restarted.kwargs["env"] == initial.kwargs["env"]
    assert restarted.kwargs["env"]["ROWSIDE_DEMO_API_PORT"] == "8100"
    assert restarted.kwargs["env"]["ROWSIDE_DEMO_FILE"] == "data/test.csv"
