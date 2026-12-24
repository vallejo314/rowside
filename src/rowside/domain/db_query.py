"""Database query request, catalog metadata, and reader error models.

Defines resource-scoped query/page/export/values requests, bounded
`DatabaseCatalog` / `DatabaseColumnInfo` schemas, and runtime errors shared by
PostgreSQL and StarRocks workers.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from rowside.domain.db_resource import RESOURCE_ID_PATTERN as RESOURCE_ID_PATTERN
from rowside.domain.query_request import MAX_SQL_CHARACTERS
from rowside.domain.query_session import SnapshotExportRequest, SnapshotRowRequest, SnapshotValuesRequest
from rowside.domain.row_request import RowRequest


class DatabaseRunRequest(RowRequest):
    """Select a provisioned resource and run one read query."""

    resource_id: str = Field(pattern=RESOURCE_ID_PATTERN)
    sql: str = Field(min_length=1, max_length=MAX_SQL_CHARACTERS)


class DatabasePageRequest(SnapshotRowRequest):
    """Page a result from the same provisioned resource."""

    resource_id: str = Field(pattern=RESOURCE_ID_PATTERN)


class DatabaseExportRequest(SnapshotExportRequest):
    """Export a scoped database result."""

    resource_id: str = Field(pattern=RESOURCE_ID_PATTERN)


class DatabaseValuesRequest(SnapshotValuesRequest):
    """Read choices from a scoped result column."""

    resource_id: str = Field(pattern=RESOURCE_ID_PATTERN)


class DatabaseColumnInfo(BaseModel):
    """Describe one granted source column without endpoint details."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_name: str
    table_name: str
    column_name: str
    data_type: str
    relation_kind: Literal["table", "view"]


class DatabaseCatalog(BaseModel):
    """Describe the connected database and its readable columns."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    database_name: str = Field(min_length=1, max_length=256)
    columns: tuple[DatabaseColumnInfo, ...] = Field(max_length=500)


class DatabaseQueryInterruptedError(RuntimeError):
    """Report a database statement interrupted by cancellation or deadline."""


class DatabaseSourceUnavailableError(RuntimeError):
    """Report a source connection that could not complete the request."""


class DatabaseAccessDeniedError(RuntimeError):
    """Report a database object outside the reader role's grants."""
