"""Check process-group cleanup without starting demo services."""

import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import cast
from unittest.mock import Mock, call

import pytest

from scripts import process_tools

ROOT = Path(__file__).resolve().parents[2]


def test_stop_reaches_a_child_after_its_group_leader_exits(tmp_path: Path) -> None:
    startupinfo = None
    creationflags = 0
    if sys.platform == "win32":
        # Isolate console signals from pytest and the user's terminal.
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        creationflags = subprocess.CREATE_NEW_CONSOLE
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("process_group_probe.py")), "controller", str(tmp_path)],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        startupinfo=startupinfo,
        creationflags=creationflags,
        capture_output=True,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert (tmp_path / "signaled").is_file()
    assert (tmp_path / "done").is_file()


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_stop_signals_the_group_even_when_the_parent_has_exited(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    process = Mock(pid=123, poll=Mock(return_value=0))
    signal_group = Mock()
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(os, "kill", signal_group)
    monkeypatch.setattr(os, "killpg", signal_group, raising=False)
    monkeypatch.setattr(signal, "CTRL_BREAK_EVENT", 1, raising=False)

    process_tools.stop([cast(subprocess.Popen[bytes], process)])

    expected = signal.CTRL_BREAK_EVENT if platform == "win32" else signal.SIGTERM
    signal_group.assert_called_once_with(123, expected)
    process.wait.assert_called_once_with(timeout=5)


@pytest.mark.parametrize(
    ("error", "status", "terminate"),
    [(ProcessLookupError(), 0, False), (OSError(), None, True), (OSError(), 0, False)],
    ids=["group-gone", "signal-failed-live-parent", "signal-failed-exited-parent"],
)
def test_stop_reaps_the_parent_when_group_signaling_fails(
    monkeypatch: pytest.MonkeyPatch, error: OSError, status: int | None, terminate: bool
) -> None:
    process = Mock(pid=123, poll=Mock(return_value=status))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "killpg", Mock(side_effect=error), raising=False)

    process_tools.stop([cast(subprocess.Popen[bytes], process)])

    assert process.terminate.call_count == int(terminate)
    process.wait.assert_called_once_with(timeout=5)


def test_stop_kills_a_direct_child_that_does_not_exit_in_time(monkeypatch: pytest.MonkeyPatch) -> None:
    process = Mock(pid=123, poll=Mock(return_value=None))
    process.wait.side_effect = [subprocess.TimeoutExpired("test-child", 5), 0]
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "killpg", Mock(), raising=False)

    process_tools.stop([cast(subprocess.Popen[bytes], process)])

    process.kill.assert_called_once_with()
    assert process.wait.call_args_list == [call(timeout=5), call()]
