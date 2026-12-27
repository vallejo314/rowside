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
_TEST_CTRL_BREAK_EVENT = 1
_TEST_SIGKILL = 9


@pytest.mark.parametrize("mode", ["controller", "controller-stubborn"], ids=["exited-leader", "shutdown-timeout"])
def test_stop_reaches_descendants(tmp_path: Path, mode: str) -> None:
    startupinfo = None
    creationflags = 0
    if sys.platform == "win32":
        # Isolate console signals from pytest and the user's terminal.
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        creationflags = subprocess.CREATE_NEW_CONSOLE
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("process_group_probe.py")), mode, str(tmp_path)],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        startupinfo=startupinfo,
        creationflags=creationflags,
        capture_output=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    if mode == "controller":
        assert (tmp_path / "signaled").is_file()
        assert (tmp_path / "done").is_file()


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_stop_signals_the_group_even_when_the_parent_has_exited(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    process = Mock(pid=123, poll=Mock(return_value=0))
    signal_group = Mock()
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(os, "kill", signal_group)
    monkeypatch.setattr(os, "killpg", signal_group, raising=False)
    monkeypatch.setattr(signal, "CTRL_BREAK_EVENT", _TEST_CTRL_BREAK_EVENT, raising=False)

    process_tools.stop([cast(subprocess.Popen[bytes], process)])

    expected = _TEST_CTRL_BREAK_EVENT if platform == "win32" else signal.SIGTERM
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


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_stop_kills_descendants_after_the_parent_times_out(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    process = Mock(pid=123, poll=Mock(return_value=None))
    process.wait.side_effect = [subprocess.TimeoutExpired("test-child", 5), 0]
    signal_group = Mock()
    taskkill = Mock(return_value=subprocess.CompletedProcess(["taskkill"], 0))
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(os, "kill", signal_group)
    monkeypatch.setattr(os, "killpg", signal_group, raising=False)
    monkeypatch.setattr(signal, "CTRL_BREAK_EVENT", 1, raising=False)
    monkeypatch.setattr(signal, "SIGKILL", _TEST_SIGKILL, raising=False)
    monkeypatch.setattr(subprocess, "run", taskkill)

    process_tools.stop([cast(subprocess.Popen[bytes], process)])

    if platform == "win32":
        taskkill.assert_called_once_with(["taskkill", "/PID", "123", "/T", "/F"], capture_output=True)
    else:
        assert signal_group.call_args_list == [call(123, signal.SIGTERM), call(123, _TEST_SIGKILL)]
        taskkill.assert_not_called()
    assert process.wait.call_args_list == [call(timeout=5), call()]


def test_stop_reaps_a_parent_when_its_group_disappears_before_force_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    process = Mock(pid=123)
    process.wait.side_effect = [subprocess.TimeoutExpired("test-child", 5), 0]
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "killpg", Mock(side_effect=[None, ProcessLookupError()]), raising=False)
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)

    process_tools.stop([cast(subprocess.Popen[bytes], process)])

    assert process.wait.call_args_list == [call(timeout=5), call()]


@pytest.mark.parametrize("parent_status", [None, 0], ids=["parent-still-running", "parent-exited"])
def test_stop_checks_parent_exit_when_taskkill_fails(
    monkeypatch: pytest.MonkeyPatch, parent_status: int | None
) -> None:
    process = Mock(pid=123, poll=Mock(return_value=parent_status))
    process.wait.side_effect = [subprocess.TimeoutExpired("test-child", 5), 0]
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "kill", Mock())
    monkeypatch.setattr(signal, "CTRL_BREAK_EVENT", 1, raising=False)
    monkeypatch.setattr(subprocess, "run", Mock(return_value=subprocess.CompletedProcess(["taskkill"], 1)))

    if parent_status is None:
        with pytest.raises(subprocess.CalledProcessError):
            process_tools.stop([cast(subprocess.Popen[bytes], process)])
    else:
        process_tools.stop([cast(subprocess.Popen[bytes], process)])
        assert process.wait.call_args_list == [call(timeout=5), call()]
