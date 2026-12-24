"""Server-verified Slack thread, message, launch-context, and shared-view target models."""

from pydantic import BaseModel, ConfigDict, Field

from rowside.domain.saved_view import SavedView, ViewerStoredState, ViewId, ViewSource

SLACK_TIMESTAMP_PATTERN = r"^[0-9]+\.[0-9]+$"
MAX_SLACK_TIMESTAMP_CHARACTERS = 32


class SlackThread(BaseModel):
    """Identify the verified root thread used for a share."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    channel_id: str = Field(min_length=1, max_length=256)
    thread_ts: str = Field(pattern=SLACK_TIMESTAMP_PATTERN, max_length=MAX_SLACK_TIMESTAMP_CHARACTERS)


class ViewMessage(BaseModel):
    """Identify a Slack message by its channel and timestamp."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    channel_id: str = Field(min_length=1, max_length=256)
    message_ts: str = Field(pattern=SLACK_TIMESTAMP_PATTERN, max_length=MAX_SLACK_TIMESTAMP_CHARACTERS)


class ViewerLaunchContext(BaseModel):
    """Retain message context and the initial shared target after ticket exchange."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    thread: SlackThread | None = None
    message: ViewMessage | None = None
    shared_view_id: ViewId | None = None


class SharedViewTarget(BaseModel):
    """Resolve a shared record or the source retained after its deletion."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    source: ViewSource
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
