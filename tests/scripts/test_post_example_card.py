"""Check grouped card commands forward their own options."""

import subprocess
import sys
from pathlib import Path

import pytest

from scripts import post_example_card, post_example_db_card, post_example_file_card


@pytest.mark.parametrize("script", ["post_example_db_card.py", "post_example_file_card.py"])
def test_card_scripts_offer_help_when_run_directly(script: str) -> None:
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, str(root / "scripts" / script), "--help"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout


@pytest.mark.parametrize("kind", ["file", "db"])
def test_grouped_card_command_forwards_options(kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    observed: list[tuple[str, list[str] | None]] = []
    monkeypatch.setattr(
        post_example_file_card,
        "main",
        lambda argv=None: observed.append(("file", argv)),
    )
    monkeypatch.setattr(
        post_example_db_card,
        "main",
        lambda argv=None: observed.append(("db", argv)),
    )

    post_example_card.main([kind, "C123", "--dry-run"])

    assert observed == [(kind, ["C123", "--dry-run"])]
