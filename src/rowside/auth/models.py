"""Validated API payloads for viewer-session exchange."""

from pydantic import BaseModel, ConfigDict, Field


class LaunchExchangeRequest(BaseModel):
    """Submit a one-time launch ticket obtained from a Work Object URL."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ticket: str = Field(min_length=1, max_length=256, repr=False)


class ViewerSessionCredentials(BaseModel):
    """Return a short-lived bearer token without putting it in a URL."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str = Field(min_length=1, repr=False)
    expires_at: int = Field(gt=0)
