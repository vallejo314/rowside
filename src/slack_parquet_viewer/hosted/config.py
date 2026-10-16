"""Validate configuration for one hosted Slack workspace pilot."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, SecretBytes, SecretStr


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
    supervisor_url: str = Field(min_length=1)
    supervisor_api_token: SecretStr = Field(min_length=32)
