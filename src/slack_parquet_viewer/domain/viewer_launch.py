"""Keep server-verified viewer destinations separate from worker scope."""

from pydantic import BaseModel, ConfigDict, Field

from slack_parquet_viewer.domain.saved_view import SavedSource, SavedView, ViewerStoredState, ViewId


class SlackThread(BaseModel):
    """Identify the verified root thread used for a share."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    channel_id: str = Field(min_length=1, max_length=256)
    thread_ts: str = Field(pattern=r"^[0-9]+\.[0-9]+$", max_length=32)


class ViewMessage(BaseModel):
    """Locate one app-owned shared-view reply."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    channel_id: str = Field(min_length=1, max_length=256)
    message_ts: str = Field(pattern=r"^[0-9]+\.[0-9]+$", max_length=32)


class ViewerLaunchContext(BaseModel):
    """Retain message context and the initial shared target after ticket exchange."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    thread: SlackThread | None = None
    shared_view_id: ViewId | None = None


class SharedViewTarget(BaseModel):
    """Resolve a shared record or the source retained after its deletion."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    source: SavedSource
    view: SavedView | None


class ViewPublication(BaseModel):
    """Return a reserved definition and any confirmed Slack reply."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    view: SavedView
    thread: SlackThread
    message: ViewMessage | None = None


class ViewerSessionState(ViewerStoredState):
    """Combine file records with this launch's verified destination and target."""

    launch: ViewerLaunchContext = ViewerLaunchContext()
    initial_view: SharedViewTarget | None = None
