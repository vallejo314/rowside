"""Versioned saved-view, preference, and viewer-state models (`SavedViewDefinition`, `SavedView`).

Defines strict (`extra="forbid"`, `allow_inf_nan=False`) durable viewer state
contracts and `normalize_view_name`, without storing result rows, credentials,
or transient IDs.
"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, field_validator, model_validator

from rowside.domain.db_resource import DATABASE_SCOPE_PREFIX, RESOURCE_ID_PATTERN, DatabaseKind
from rowside.domain.query_request import MAX_SQL_CHARACTERS
from rowside.domain.query_session import QueryApplyRequest
from rowside.domain.row_request import MAX_SORT_KEYS, SortKey, validate_sort_columns
from rowside.domain.string_filter import StringFilter
from rowside.domain.viewer_scope import ViewerScope
from rowside.domain.workbook import WorkbookSelection

MAX_VIEW_NAME_CHARACTERS = 100
VIEW_ID_PATTERN = r"^[0-9a-f]{32}$"

type ViewKind = Literal["private", "shared"]
type ViewerTheme = Literal["dark", "light"]
type ViewId = Annotated[str, Field(pattern=VIEW_ID_PATTERN)]
type ViewName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_VIEW_NAME_CHARACTERS)
]

_VIEW_NAME_ADAPTER: TypeAdapter[str] = TypeAdapter(ViewName)


class StateModel(BaseModel):
    """Reject fields outside the versioned viewer contract."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class SavedSource(StateModel):
    """Identify a file and an optional workbook selection across worker restarts."""

    kind: Literal["file"] = "file"
    file_id: str = Field(min_length=1, max_length=256)
    workbook: WorkbookSelection | None = None

    @field_validator("file_id")
    @classmethod
    def require_file_namespace(cls, value: str) -> str:
        """Keep file references out of the reserved database namespace."""
        if value.startswith(DATABASE_SCOPE_PREFIX):
            raise ValueError("File sources cannot use database scope keys")
        return value


class DatabaseSavedSource(StateModel):
    """Identify a configured resource without retaining connection details."""

    kind: Literal["database"] = "database"
    resource_id: str = Field(pattern=RESOURCE_ID_PATTERN)
    engine: DatabaseKind = "postgres"


type ViewSource = Annotated[SavedSource | DatabaseSavedSource, Field(discriminator="kind")]


class SavedGridState(StateModel):
    """Keep the same normalized sorts and filters used by result paging."""

    sorts: tuple[SortKey, ...] = Field(default=(), max_length=MAX_SORT_KEYS)
    filters: dict[str, StringFilter] = Field(default_factory=dict, max_length=200)

    @model_validator(mode="after")
    def validate_sorts(self) -> Self:
        """Reject ambiguous sort priorities."""
        validate_sort_columns(self.sorts)
        return self


class ColumnLayout(StateModel):
    """Remember a column's layout using its result name and type."""

    column: str = Field(min_length=1, max_length=1024)
    data_type: str = Field(min_length=1, max_length=1024)
    width: float = Field(ge=40, le=10000)
    flex: float | None = Field(default=None, ge=0, le=100)
    hidden: bool = False
    pinned: Literal["left", "right"] | None = None


class SavedViewDefinition(StateModel):
    """Versioned query, grid, and column-layout definition without rows, credentials, or transient IDs.

    Version 1 pairs with `SavedSource` (migrating legacy v1 payloads lacking
    `source.kind`), version 2 pairs with PostgreSQL `DatabaseSavedSource`, and
    version 3 pairs with `DatabaseSavedSource` with an explicitly supplied
    `engine`. Rejects duplicate layout column names and blank SQL.
    """

    version: Literal[1, 2, 3] = 1
    source: ViewSource
    sql: str = Field(min_length=1, max_length=MAX_SQL_CHARACTERS)
    grid: SavedGridState = Field(default_factory=SavedGridState)
    columns: tuple[ColumnLayout, ...] = Field(default=(), max_length=200)
    result_view: Literal["table", "json"] = "table"

    def query_request(self) -> QueryApplyRequest:
        """Convert a file-backed view into a 50-row `QueryApplyRequest`.

        Raises:
            ValueError: If `self.source` is not a `SavedSource` (database views
                cannot run in a file worker).
        """
        if not isinstance(self.source, SavedSource):
            raise ValueError("A database view cannot run in a file worker")
        return QueryApplyRequest(
            sql=self.sql,
            workbook=self.source.workbook,
            start_row=0,
            end_row=50,
            sorts=self.grid.sorts,
            filters=self.grid.filters,
        )

    @model_validator(mode="before")
    @classmethod
    def migrate_file_source(cls, value: object) -> object:
        """Read version-one file definitions written before source tags existed."""
        if isinstance(value, dict) and isinstance(value.get("source"), dict):
            source = value["source"]
            if "kind" not in source and "file_id" in source:
                return {**value, "source": {"kind": "file", **source}}
        return value

    @model_validator(mode="after")
    def validate_definition(self) -> Self:
        """Check source/version compatibility, unique layout columns, and nonblank SQL."""
        if (self.version == 1) != isinstance(self.source, SavedSource):
            raise ValueError("The view version does not match its source kind")
        if isinstance(self.source, DatabaseSavedSource):
            if self.version == 2 and self.source.engine != "postgres":
                raise ValueError("Version-two database views belong to PostgreSQL")
            if self.version == 3 and "engine" not in self.source.model_fields_set:
                raise ValueError("Version-three database views require an explicit engine")
        names = [column.column for column in self.columns]
        if len(names) != len(set(names)):
            raise ValueError("Each layout column may appear only once")
        if not self.sql.strip():
            raise ValueError("SQL must not be blank")
        return self


class SavedView(StateModel):
    """Return a private or shared definition and its write revision."""

    id: ViewId
    name: ViewName
    revision: int = Field(ge=1)
    definition: SavedViewDefinition
    kind: ViewKind = "private"
    reply_warning: str | None = None


class ViewReference(StateModel):
    """Identify an active record within the authenticated file scope."""

    kind: ViewKind
    id: ViewId
    revision: int = Field(ge=1)


class DeletedView(StateModel):
    """Identify a removed private or shared definition."""

    id: str


class DeleteViewRequest(StateModel):
    """Delete a saved view only if its stored revision still matches."""

    view_id: ViewId
    expected_revision: int = Field(ge=1)


class SaveViewRequest(StateModel):
    """Create a view or replace the explicitly named revision."""

    name: ViewName
    definition: SavedViewDefinition
    view_id: ViewId | None = None
    expected_revision: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_revision(self) -> Self:
        """Require a revision when replacing an existing record."""
        if (self.view_id is None) != (self.expected_revision is None):
            raise ValueError("An update requires both view ID and expected revision")
        return self


class ShareViewRequest(StateModel):
    """Copy a private revision under a shared name using one publication key."""

    private_view_id: ViewId
    expected_revision: int = Field(ge=1)
    name: ViewName
    operation_id: str = Field(pattern=VIEW_ID_PATTERN)


class CopyToPrivateRequest(StateModel):
    """Copy a shared revision, replacing a private view with the same name."""

    shared_view_id: ViewId
    expected_revision: int = Field(ge=1)


class UpdateSharedViewRequest(StateModel):
    """Replace an existing shared revision without creating another record."""

    view_id: ViewId
    expected_revision: int = Field(ge=1)
    name: ViewName
    definition: SavedViewDefinition


class Preferences(StateModel):
    """Store personal theme independently of any shared view."""

    theme: ViewerTheme = "dark"
    revision: int = Field(default=0, ge=0)


class PreferenceUpdate(StateModel):
    """Replace preferences only if their stored revision still matches."""

    theme: ViewerTheme
    expected_revision: int = Field(ge=0)


class ViewerStoredState(StateModel):
    """Return records for the authenticated user and current file."""

    scope: ViewerScope
    preferences: Preferences
    views: tuple[SavedView, ...]


def normalize_view_name(name: str) -> str:
    """Strip whitespace, validate `1..MAX_VIEW_NAME_CHARACTERS`, and casefold `name` for uniqueness checks.

    Raises:
        ValueError: If `name` is blank or exceeds `MAX_VIEW_NAME_CHARACTERS`
            after stripping whitespace.
    """
    return _VIEW_NAME_ADAPTER.validate_python(name).casefold()
