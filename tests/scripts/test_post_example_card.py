"""Check grouped card commands forward their own options."""

import pytest

from scripts import post_example_card, post_example_db_card, post_example_file_card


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
