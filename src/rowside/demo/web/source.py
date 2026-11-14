"""Select the fixed source file for the local web demo."""

import os
from pathlib import Path
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict

from rowside.demo.fixtures.paths import DEFAULT_FIXTURE_PATH, DOWNLOADED_FIXTURE_PATH
from rowside.settings import reject_legacy_settings

type DemoSourceKind = Literal["generated", "slack_file"]


class SelectedDemoSource(NamedTuple):
    """Keep the selected path and its browser-facing source kind together."""

    path: Path
    kind: DemoSourceKind


class DemoSourceInfo(BaseModel):
    """Tell the browser which local example source the API selected."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: DemoSourceKind
    filename: str


def selected_demo_source() -> SelectedDemoSource:
    """Choose the generated fixture or its downloaded Slack copy.

    Raises:
        ValueError: If ``ROWSIDE_DEMO_USE_SLACK_FILE`` is neither ``0`` nor ``1``.
    """
    reject_legacy_settings(os.environ)
    configured = os.environ.get("ROWSIDE_DEMO_FILE")
    if configured:
        return SelectedDemoSource(path=Path(configured).expanduser().resolve(), kind="generated")
    setting = os.environ.get("ROWSIDE_DEMO_USE_SLACK_FILE", "0")
    if setting == "0":
        return SelectedDemoSource(path=DEFAULT_FIXTURE_PATH, kind="generated")
    if setting == "1":
        return SelectedDemoSource(path=DOWNLOADED_FIXTURE_PATH, kind="slack_file")
    raise ValueError("ROWSIDE_DEMO_USE_SLACK_FILE must be 0 or 1")
