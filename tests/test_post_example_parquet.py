"""Check the explicit Slack fixture-upload command without posting a file."""

import importlib.util
import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest


def test_dry_run_generates_the_fixture_without_a_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    command = _load_command()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(command, "DEFAULT_FIXTURE_PATH", tmp_path / "data" / "example-orders.parquet")
    monkeypatch.setattr(sys, "argv", ["post_example_parquet.py", "C0C5EK1LTBQ", "--dry-run"])
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)

    cast(Callable[[], None], command.main)()

    assert (tmp_path / "data" / "example-orders.parquet").is_file()
    assert not (tmp_path / ".tools" / "example-parquet-upload.json").exists()


def test_upload_records_file_and_rejects_a_duplicate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    command = _load_command()
    calls: list[dict[str, object]] = []

    class FakeWebClient:
        def __init__(self, token: str) -> None:
            assert token == "xoxb-test"

        def files_upload_v2(self, **kwargs: object) -> dict[str, object]:
            calls.append(kwargs)
            return {"file": {"id": "F0TEST"}}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(command, "DEFAULT_FIXTURE_PATH", tmp_path / "data" / "example-orders.parquet")
    monkeypatch.setattr(command, "WebClient", FakeWebClient)
    monkeypatch.setattr(sys, "argv", ["post_example_parquet.py", "C0C5EK1LTBQ"])
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")

    main = cast(Callable[[], None], command.main)
    main()

    record = json.loads((tmp_path / ".tools" / "example-parquet-upload.json").read_text(encoding="utf-8"))
    assert record == {"file_id": "F0TEST", "channel_id": "C0C5EK1LTBQ"}
    assert calls[0]["channel"] == "C0C5EK1LTBQ"
    with pytest.raises(ValueError, match="already recorded"):
        main()
    assert len(calls) == 1


def _load_command() -> ModuleType:
    """Load the standalone command without making scripts an installable package."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "post_example_parquet.py"
    spec = importlib.util.spec_from_file_location("post_example_parquet_command", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load the fixture-upload command")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
