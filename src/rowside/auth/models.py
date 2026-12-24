"""Pydantic payloads for viewer launch exchange, session recovery, and capacity errors.

`LaunchExchangeRequest` and `ViewerSessionCredentials` are frozen, forbid extra
fields, and hide `ticket` and `token` from `repr` so credentials stay out of
logs. `LaunchCapacityResponse` carries the HTTP 503 capacity body.
"""

from typing import Literal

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
    launch_reference: str = Field(pattern=r"^[a-f0-9]{64}$")


class LaunchCapacityResponse(BaseModel):
    """Identify a capacity refusal that leaves the launch ticket unused."""

    detail: str = "Viewer capacity reached; retry"
    code: Literal["viewer_capacity"] = "viewer_capacity"
