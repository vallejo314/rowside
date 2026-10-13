"""Select the fixed Parquet source for the local web demo."""

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from slack_parquet_viewer.demo.fixture import DEFAULT_FIXTURE_PATH
from slack_parquet_viewer.demo.slack_fixture import DOWNLOADED_FIXTURE_PATH

type DemoSourceKind = Literal["generated", "slack_file"]


class DemoSourceInfo(BaseModel):
    """Tell the browser which local example source the API selected."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: DemoSourceKind
    filename: str


def selected_demo_source() -> tuple[Path, DemoSourceKind]:
    """Choose the generated fixture or its downloaded Slack copy.

    Raises:
        ValueError: If ``SPV_DEMO_USE_SLACK_FILE`` is neither ``0`` nor ``1``.
    """
    setting = os.environ.get("SPV_DEMO_USE_SLACK_FILE", "0")
    if setting == "0":
        return DEFAULT_FIXTURE_PATH, "generated"
    if setting == "1":
        return DOWNLOADED_FIXTURE_PATH, "slack_file"
    raise ValueError("SPV_DEMO_USE_SLACK_FILE must be 0 or 1")
