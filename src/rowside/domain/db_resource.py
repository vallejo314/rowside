"""Validate operator-owned PostgreSQL reader resources and Slack access."""

from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

LOCAL_DEMO_NETWORK = "rowside-pg-demo_database"
type SlackUserId = Annotated[str, StringConstraints(pattern=r"^[UW][A-Z0-9]+$", max_length=32)]


class DatabaseResourceInfo(BaseModel):
    """Expose only a resource's public identity to an authorized viewer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    label: str
    kind: Literal["postgres"] = "postgres"


class DatabaseResource(BaseModel):
    """Bind one configured resource to a reader secret and network policy."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9-]{1,63}$")
    label: str = Field(min_length=1, max_length=80)
    kind: Literal["postgres"] = "postgres"
    team_id: str = Field(pattern=r"^T[A-Z0-9]+$", max_length=32)
    allowed_user_ids: frozenset[SlackUserId] = frozenset()
    host: str = Field(pattern=r"^[A-Za-z0-9.-]+$", max_length=253)
    port: int = Field(ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    password_file: Path = Field(repr=False)
    docker_network: str = Field(pattern=r"^[A-Za-z0-9_.-]+$", max_length=128)
    transport: Literal["isolated_local", "verify_full"]

    def is_allowed(self, team_id: str, user_id: str) -> bool:
        """Check an explicit team and user grant for this resource."""
        return self.team_id == team_id and user_id in self.allowed_user_ids

    def public_info(self) -> DatabaseResourceInfo:
        """Return a name and stable ID without connection details."""
        return DatabaseResourceInfo(id=self.id, label=self.label)

    @model_validator(mode="after")
    def validate_transport(self) -> Self:
        """Bind the plaintext exception to the isolated synthetic demo."""
        if self.docker_network in {"bridge", "host", "none"}:
            raise ValueError("A database resource requires a dedicated Docker network")
        if self.transport == "isolated_local" and (self.host != "db" or self.docker_network != LOCAL_DEMO_NETWORK):
            raise ValueError("Plaintext PostgreSQL is restricted to the isolated local demo")
        return self


class DatabaseResourceRegistry(BaseModel):
    """Hold only provisioned resources with unique public IDs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    resources: tuple[DatabaseResource, ...] = Field(default=(), max_length=64)

    def allowed(self, team_id: str, user_id: str) -> tuple[DatabaseResourceInfo, ...]:
        """List only resources granted to the authenticated Slack user."""
        return tuple(resource.public_info() for resource in self.resources if resource.is_allowed(team_id, user_id))

    def require(self, resource_id: str, team_id: str, user_id: str) -> DatabaseResource:
        """Resolve an authorized ID without revealing whether a denied ID exists.

        Raises:
            LookupError: If the resource is unconfigured or unavailable to this user.
        """
        for resource in self.resources:
            if resource.id == resource_id and resource.is_allowed(team_id, user_id):
                return resource
        raise LookupError("Database resource is unavailable")

    @model_validator(mode="after")
    def validate_unique_ids(self) -> Self:
        """Reject duplicate names before either process can select a source."""
        identifiers = [resource.id for resource in self.resources]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("Each database resource ID must be unique")
        return self


def load_database_resources(
    root: Path, registry_path: Path | None, *, expected_team_id: str | None = None
) -> DatabaseResourceRegistry:
    """Read an optional operator file and reject missing secret references.

    Args:
        root: Checkout root for relative credential paths.
        registry_path: Trusted path to a JSON registry, or absent for file-only mode.
        expected_team_id: The hosted pilot's single Slack workspace, when known.

    Returns:
        Validated resources without loading credential values.

    Raises:
        ValueError: If a configured profile is missing, invalid, or incomplete.
    """
    if registry_path is None:
        return DatabaseResourceRegistry()
    path = (root / registry_path).resolve()
    if not path.is_file():
        raise ValueError("Configured database resource file is unavailable")
    registry = DatabaseResourceRegistry.model_validate_json(path.read_text(encoding="utf-8"))
    for resource in registry.resources:
        if expected_team_id is not None and resource.team_id != expected_team_id:
            raise ValueError("Database resource belongs to a different Slack team")
        password_path = root / resource.password_file
        if password_path.is_symlink() or not password_path.is_file():
            raise ValueError("Configured database reader secret file is unavailable")
    return registry
