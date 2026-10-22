"""Validate configuration for one hosted Slack workspace pilot."""

from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, SecretBytes, SecretStr, model_validator

from rowside.domain.export import DEFAULT_PENDING_EXPORT_MIB
from rowside.domain.worker_limits import WorkerLimits


class HostedPilotConfig(BaseModel):
    """Keep Slack credentials and viewer signing material out of repr output."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    team_id: str = Field(min_length=3, max_length=32, pattern=r"^T[A-Z0-9]+$")
    bot_token: SecretStr = Field(min_length=1)
    signing_secret: SecretStr = Field(min_length=1)
    client_id: str = Field(min_length=1)
    client_secret: SecretStr = Field(min_length=1)
    viewer_origin: str = Field(min_length=1)
    viewer_signing_key: SecretBytes = Field(min_length=32)
    oauth_database: Path
    private_file_root: Path
    state_directory: Path = Path("data/rowside/viewer-state")
    supervisor_url: str = Field(min_length=1)
    supervisor_api_token: SecretStr = Field(min_length=32)
    db_resources_file: Path | None = None
    workspace_root: Path = Path(".")
    worker_limits: WorkerLimits = Field(default_factory=WorkerLimits)
    pending_export_mib: int = Field(default=DEFAULT_PENDING_EXPORT_MIB, ge=1)

    @model_validator(mode="after")
    def validate_pending_export_memory(self) -> Self:
        """Keep room for at least one export in the API's download cache."""
        if self.pending_export_mib < self.worker_limits.max_export_mib:
            raise ValueError("Pending export memory must cover one configured export")
        return self
