"""Check registry failures in the PostgreSQL reader smoke command."""

import traceback
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import pg_reader_demo


def test_invalid_registry_is_redacted_before_a_worker_can_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "resources.json"
    config.write_text('{"password": "LEAK"}', encoding="utf-8")
    monkeypatch.setattr(pg_reader_demo, "ROOT", tmp_path)
    monkeypatch.setattr(pg_reader_demo, "REGISTRY", Path("resources.json"))
    session = Mock()
    monkeypatch.setattr(pg_reader_demo, "DatabaseContainerSession", session)

    with pytest.raises(ValueError) as error:
        pg_reader_demo.main()

    report = "".join(traceback.format_exception(error.value))
    assert "LEAK" not in report
    assert str(error.value) == "Configured database resource file is invalid"
    session.assert_not_called()
