"""Validated settings model (`HostedPilotConfig`) and env loader (`hosted_config_from_env`) for the hosted pilot.

Wraps Slack tokens, signing keys, and supervisor bearer tokens in Pydantic
secret types with `hide_input_in_errors=True` so credentials don't leak into
reprs or validation errors.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, SecretBytes, SecretStr, model_validator

from rowside.domain.export import DEFAULT_PENDING_EXPORT_MIB
from rowside.domain.worker_limits import WorkerLimits, worker_limits_from_env
from rowside.settings import DEFAULT_OAUTH_DATABASE, DEFAULT_PRIVATE_FILE_ROOT, DEFAULT_STATE_DIRECTORY


class HostedPilotConfig(BaseModel):
    """Frozen single-workspace settings for the hosted API.

    Forbids unknown fields, hides input values in validation errors, and
    requires `pending_export_mib >= worker_limits.max_export_mib` so the API's
    download cache can always hold at least one full export.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    team_id: str = Field(min_length=3, max_length=32, pattern=r"^T[A-Z0-9]+$")
    bot_token: SecretStr = Field(min_length=1)
    signing_secret: SecretStr = Field(min_length=1)
    client_id: str = Field(min_length=1)
    client_secret: SecretStr = Field(min_length=1)
    viewer_origin: str = Field(min_length=1)
    viewer_signing_key: SecretBytes = Field(min_length=32)
    oauth_database: Path
    private_file_root: Path
    state_directory: Path = Path(DEFAULT_STATE_DIRECTORY)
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


def hosted_config_from_env(environ: Mapping[str, str], *, workspace_root: Path) -> HostedPilotConfig:
    """Parse hosted settings from `environ` without creating clients or starting the app.

    Reads required `SLACK_*` and `ROWSIDE_*` keys (decoding
    `ROWSIDE_VIEWER_SIGNING_KEY_HEX` from hex) and applies `DEFAULT_*` fallbacks
    for optional storage paths. Keeps configured paths as supplied; the launcher
    resolves profile paths before invoking the entrypoint.

    Raises:
        KeyError: If a required environment variable is missing.
        ValueError: If `ROWSIDE_VIEWER_SIGNING_KEY_HEX` is not valid hex, a
            legacy `SPV_*` or web-demo env var is set, or Pydantic validation
            fails (`ValidationError`).
    """
    return HostedPilotConfig.model_validate(
        {
            "team_id": environ["ROWSIDE_TEAM_ID"],
            "bot_token": environ["SLACK_BOT_TOKEN"],
            "signing_secret": environ["SLACK_SIGNING_SECRET"],
            "client_id": environ["SLACK_CLIENT_ID"],
            "client_secret": environ["SLACK_CLIENT_SECRET"],
            "viewer_origin": environ["ROWSIDE_PUBLIC_ORIGIN"],
            "viewer_signing_key": bytes.fromhex(environ["ROWSIDE_VIEWER_SIGNING_KEY_HEX"]),
            "oauth_database": Path(environ.get("ROWSIDE_OAUTH_DATABASE", DEFAULT_OAUTH_DATABASE)),
            "private_file_root": Path(environ.get("ROWSIDE_PRIVATE_FILE_ROOT", DEFAULT_PRIVATE_FILE_ROOT)),
            "state_directory": Path(environ.get("ROWSIDE_STATE_DIRECTORY", DEFAULT_STATE_DIRECTORY)),
            "supervisor_url": environ["ROWSIDE_SUPERVISOR_URL"],
            "supervisor_api_token": environ["ROWSIDE_SUPERVISOR_API_TOKEN"],
            "db_resources_file": environ.get("ROWSIDE_DB_RESOURCES_FILE") or None,
            "workspace_root": workspace_root,
            "worker_limits": worker_limits_from_env(environ),
            "pending_export_mib": environ.get("ROWSIDE_PENDING_EXPORT_MIB", DEFAULT_PENDING_EXPORT_MIB),
        }
    )
