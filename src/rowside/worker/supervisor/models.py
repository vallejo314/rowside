"""Pydantic request and response models for the internal supervisor HTTP API.

Includes `OpenWorkerRequest`, `OpenWorkerResponse`, and `ExpiredWorkerResource`
to validate 32-hex source keys, opaque 32-character session IDs, and HTTP 410
expiry codes between `SupervisorHttpClient` and the supervisor FastAPI routes.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from rowside.domain.source_reader import FileReader


class OpenWorkerRequest(BaseModel):
    """Select a host-owned file and its checked reader by directory key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_key: str = Field(pattern=r"^[0-9a-f]{32}$")
    reader: FileReader


class OpenWorkerResponse(BaseModel):
    """Return the opaque ID for one running private worker."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: str = Field(pattern=r"^[A-Za-z0-9_-]{32}$")


class ExpiredWorkerResource(BaseModel):
    """Distinguish a dead worker from a missing result in its live worker."""

    code: Literal["unknown_session", "unknown_result"]
