"""Operator-configured database resource models, registry, and startup loader.

Defines `DatabaseResource`, `DatabaseResourceRegistry`, `DatabaseResourceInfo`,
`validate_database_connection_overrides`, `database_scope_key`, and
`load_database_resources` to bind Slack user grants to dedicated Docker
networks and transport policies without leaking secrets.
"""

from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

LOCAL_DEMO_NETWORK = "rowside-pg-demo_database"
STARROCKS_DEMO_NETWORK = "rowside-starrocks-demo_database"
DATABASE_SCOPE_PREFIX = "db:"
RESOURCE_ID_PATTERN = r"^[a-z][a-z0-9-]{1,63}$"
CONNECT_HOST_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"
STARROCKS_SYSTEM_DATABASES = frozenset({"information_schema", "sys", "statistics", "mysql", "performance_schema"})
type SlackUserId = Annotated[str, StringConstraints(pattern=r"^[UW][A-Z0-9]+$", max_length=32)]
type DatabaseKind = Literal["postgres", "starrocks"]
type DatabaseTransport = Literal["isolated_local", "starrocks_demo", "verify_full"]


class DatabaseResourceInfo(BaseModel):
    """Expose only a resource's public identity to an authorized viewer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    label: str
    kind: DatabaseKind = "postgres"


class DatabaseResource(BaseModel):
    """Provisioned PostgreSQL or StarRocks reader resource with grant, network, and transport rules.

    `password_file` and `ca_cert_file` are excluded from `repr`. Rejects shared
    Docker networks (`bridge`, `host`, `none`), StarRocks system databases,
    PostgreSQL database names over 128 characters, and plaintext transports
    outside their isolated local demo host and network. Restricts forwarder and
    custom CA overrides (`connect_host`, `connect_port`, `ca_cert_file`) to
    `verify_full` and requires `connect_host` whenever `connect_port` is set.
    Because `ca_cert_file` is public PEM material bind-mounted read-only into
    unprivileged DB workers, it must be readable by worker UID `65532`
    (`65532:65532`, such as mode `0644`).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=RESOURCE_ID_PATTERN)
    label: str = Field(min_length=1, max_length=80)
    kind: DatabaseKind = "postgres"
    team_id: str = Field(pattern=r"^T[A-Z0-9]+$", max_length=32)
    allowed_user_ids: frozenset[SlackUserId] = frozenset()
    host: str = Field(pattern=r"^[A-Za-z0-9.-]+$", max_length=253)
    port: int = Field(ge=1, le=65535)
    connect_host: str | None = Field(default=None, pattern=CONNECT_HOST_PATTERN, max_length=253)
    connect_port: int | None = Field(default=None, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=256)
    username: str = Field(min_length=1, max_length=128)
    password_file: Path = Field(repr=False)
    ca_cert_file: Path | None = Field(default=None, repr=False)
    docker_network: str = Field(pattern=r"^[A-Za-z0-9_.-]+$", max_length=128)
    transport: DatabaseTransport

    def is_allowed(self, team_id: str, user_id: str) -> bool:
        """Check an explicit team and user grant for this resource."""
        return self.team_id == team_id and user_id in self.allowed_user_ids

    def public_info(self) -> DatabaseResourceInfo:
        """Return a name and stable ID without connection details."""
        return DatabaseResourceInfo(id=self.id, label=self.label, kind=self.kind)

    @model_validator(mode="after")
    def validate_transport(self) -> Self:
        """Enforce source-specific name, forwarder, CA, and transport limits."""
        if self.docker_network in {"bridge", "host", "none"}:
            raise ValueError("A database resource requires a dedicated Docker network")
        validate_database_connection_overrides(
            transport=self.transport,
            connect_host=self.connect_host,
            connect_port=self.connect_port,
            has_ca_cert=self.ca_cert_file is not None,
        )
        if self.kind == "starrocks":
            self._validate_starrocks()
            return self
        self._validate_postgres()
        return self

    def _validate_starrocks(self) -> None:
        if self.database.casefold() in STARROCKS_SYSTEM_DATABASES:
            raise ValueError("StarRocks system databases cannot be reader sources")
        if self.transport == "starrocks_demo":
            if self.host != "starrocks" or self.docker_network != STARROCKS_DEMO_NETWORK:
                raise ValueError("Plaintext StarRocks is restricted to the isolated local demo")
        elif self.transport != "verify_full":
            raise ValueError("StarRocks requires verified TLS outside its isolated local demo")

    def _validate_postgres(self) -> None:
        if len(self.database) > 128:
            raise ValueError("PostgreSQL database name exceeds 128 characters")
        if self.transport == "starrocks_demo":
            raise ValueError("The StarRocks demo transport requires a StarRocks resource")
        if self.transport == "isolated_local" and (self.host != "db" or self.docker_network != LOCAL_DEMO_NETWORK):
            raise ValueError("Plaintext PostgreSQL is restricted to the isolated local demo")


class DatabaseResourceRegistry(BaseModel):
    """Immutable registry of up to 64 configured database resources with unique IDs."""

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
        """Reject duplicate resource IDs in the configured registry."""
        identifiers = [resource.id for resource in self.resources]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("Each database resource ID must be unique")
        return self


def validate_database_connection_overrides(
    *,
    transport: DatabaseTransport,
    connect_host: str | None,
    connect_port: int | None,
    has_ca_cert: bool,
) -> None:
    """Validate forwarder and custom CA overrides against `transport` and `connect_host`.

    Raises `ValueError` if `connect_host` is an empty string, if `connect_port`
    is set without `connect_host`, or if `connect_host`, `connect_port`, or
    `has_ca_cert` is used outside `transport="verify_full"`.
    """
    if connect_host == "":
        raise ValueError("connect_host must not be empty")
    if connect_port is not None and connect_host is None:
        raise ValueError("connect_port requires connect_host")
    if (connect_host is not None or connect_port is not None) and transport != "verify_full":
        raise ValueError("Forwarder connection overrides require verify_full transport")
    if has_ca_cert and transport != "verify_full":
        raise ValueError("A custom CA certificate requires verify_full transport")


def database_scope_key(resource_id: str, kind: DatabaseKind) -> str:
    """Build the viewer-state scope key for a database resource.

    Returns `"db:<resource_id>"` for PostgreSQL (preserving existing saved-view
    keys) and `"db:<kind>:<resource_id>"` for other engines.
    """
    return (
        f"{DATABASE_SCOPE_PREFIX}{resource_id}"
        if kind == "postgres"
        else f"{DATABASE_SCOPE_PREFIX}{kind}:{resource_id}"
    )


def load_database_resources(
    root: Path, registry_path: Path | None, *, expected_team_id: str | None = None
) -> DatabaseResourceRegistry:
    """Load and validate an optional JSON database resource registry relative to `root`.

    Returns an empty `DatabaseResourceRegistry` when `registry_path` is `None`.
    Verifies every resource matches `expected_team_id` (when given) and that
    each `password_file` and optional `ca_cert_file` exists as a regular
    non-symlink file without reading its contents. Suppresses Pydantic
    exception chains so raw config values never appear in startup tracebacks.

    Raises:
        ValueError: If `registry_path` is missing or invalid, a resource
            belongs to another team, or a `password_file` or `ca_cert_file` is
            missing or a symlink.
    """
    if registry_path is None:
        return DatabaseResourceRegistry()
    path = (root / registry_path).resolve()
    if not path.is_file():
        raise ValueError("Configured database resource file is unavailable")
    try:
        registry = DatabaseResourceRegistry.model_validate_json(path.read_text(encoding="utf-8"))
    except ValueError:
        # Validation errors can include raw input; do not chain them into startup tracebacks.
        raise ValueError("Configured database resource file is invalid") from None
    for resource in registry.resources:
        if expected_team_id is not None and resource.team_id != expected_team_id:
            raise ValueError("Database resource belongs to a different Slack team")
        password_path = root / resource.password_file
        if password_path.is_symlink() or not password_path.is_file():
            raise ValueError("Configured database reader secret file is unavailable")
        if resource.ca_cert_file is not None:
            ca_path = root / resource.ca_cert_file
            if ca_path.is_symlink() or not ca_path.is_file():
                raise ValueError("Configured database CA certificate file is unavailable")
    return registry
