"""Row validators and `StateDataError` for stored viewer-state records.

Provides `read_view`, `read_definition`, `parse_source`, and `source_key` for
`ViewerStateStore` when reading rows back from DuckDB. Parse and validation
failures raise `StateDataError` with `from None`, and scope mismatches raise a
bare `StateDataError`, keeping stored SQL, filters, and source JSON out of logs
and HTTP responses.
"""

import json

from pydantic import TypeAdapter, ValidationError

from rowside.domain.db_resource import database_scope_key
from rowside.domain.saved_view import (
    DatabaseSavedSource,
    SavedSource,
    SavedView,
    SavedViewDefinition,
    ViewKind,
    ViewSource,
)
from rowside.domain.viewer_scope import ViewerScope

_SOURCE_ADAPTER: TypeAdapter[ViewSource] = TypeAdapter(ViewSource)


class StateDataError(RuntimeError):
    """Report invalid stored view data or inconsistent source references."""


def read_view(
    scope: ViewerScope,
    view_id: str,
    name: str,
    raw_definition: str,
    revision: int,
    *,
    kind: ViewKind = "private",
    source: ViewSource | None = None,
) -> SavedView:
    """Validate one stored view row against `scope` and build a `SavedView`.

    Validates `raw_definition` via `read_definition` first. If `source` is
    supplied (for shared views), it must match `definition.source`. Raises
    `StateDataError` with `from None` on Pydantic failures so raw stored values
    stay out of error details.
    """
    definition = read_definition(scope, raw_definition, source=source)
    try:
        return SavedView(id=view_id, name=name, definition=definition, revision=revision, kind=kind)
    except ValidationError:
        raise StateDataError("Stored view metadata is invalid") from None


def read_definition(scope: ViewerScope, raw: str, *, source: ViewSource | None = None) -> SavedViewDefinition:
    """Parse a stored definition JSON string and verify it belongs to `scope`.

    Checks that `source_key(definition.source)` matches `scope.file_id`, and
    that `definition.source == source` when `source` is given. Raises
    `StateDataError` on parse failure (`from None`) or source mismatch.
    """
    try:
        definition = SavedViewDefinition.model_validate_json(raw)
    except ValueError:
        raise StateDataError("Stored view definition is invalid") from None
    if source_key(definition.source) != scope.file_id:
        raise StateDataError("Stored view source is inconsistent with its scope")
    if source is not None and definition.source != source:
        raise StateDataError("Stored view source is inconsistent with its definition")
    return definition


def source_key(source: ViewSource) -> str:
    """Return the key stored in the `file_id` column.

    File sources use `source.file_id`; database sources use
    `database_scope_key(source.resource_id, source.engine)` so both source
    kinds share the same table layout without colliding.
    """
    if isinstance(source, SavedSource):
        return source.file_id
    assert isinstance(source, DatabaseSavedSource)
    return database_scope_key(source.resource_id, source.engine)


def parse_source(raw: str, *, expected_key: str) -> ViewSource:
    """Parse a stored source JSON column and verify it matches `expected_key`.

    Older file source records predate the `"kind"` field; when `"file_id"` is
    present without `"kind"`, inserts `"kind": "file"` before validating.
    Raises `StateDataError` on invalid JSON/schema (`from None`) or if the
    parsed source maps to a different storage key.
    """
    try:
        value = json.loads(raw)
        if isinstance(value, dict) and "kind" not in value and "file_id" in value:
            value = {"kind": "file", **value}
        source = _SOURCE_ADAPTER.validate_python(value)
    except (ValueError, TypeError):
        raise StateDataError("Stored view source is invalid") from None
    if source_key(source) != expected_key:
        raise StateDataError("Stored view source is inconsistent with its scope")
    return source
