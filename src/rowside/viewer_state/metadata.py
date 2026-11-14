"""Validate persisted viewer metadata and keep invalid values out of errors."""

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
    """Validate a stored view without including its contents in errors."""
    definition = read_definition(scope, raw_definition, source=source)
    try:
        return SavedView(id=view_id, name=name, definition=definition, revision=revision, kind=kind)
    except ValidationError:
        raise StateDataError("Stored view metadata is invalid") from None


def read_definition(scope: ViewerScope, raw: str, *, source: ViewSource | None = None) -> SavedViewDefinition:
    """Reject invalid definitions without including stored JSON in errors."""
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
    """Return the saved source's file or database storage key."""
    if isinstance(source, SavedSource):
        return source.file_id
    assert isinstance(source, DatabaseSavedSource)
    return database_scope_key(source.resource_id, source.engine)


def parse_source(raw: str, *, expected_key: str) -> ViewSource:
    """Validate a stored source and require its recorded scope key.

    Legacy file sources may omit their kind. Invalid contents are excluded
    from the raised error and its displayed exception chain.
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
