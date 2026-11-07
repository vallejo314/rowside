import json

import pytest
from pydantic import ValidationError

from rowside.domain.saved_view import (
    CopyToPrivateRequest,
    SavedSource,
    SavedView,
    SavedViewDefinition,
    SaveViewRequest,
    ShareViewRequest,
    UpdateSharedViewRequest,
    ViewReference,
    normalize_view_name,
)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("  Large Orders\t", "large orders"),
        ("Straße", "strasse"),
        ("STRASSE", "strasse"),
        ("ΟΣ", "οσ"),
        ("ος", "οσ"),
        ("Open  Orders", "open  orders"),
        ("ß" * 100, "ss" * 100),
    ],
)
def test_name_keys_trim_and_casefold_without_collapsing_internal_spaces(name: str, expected: str) -> None:
    assert normalize_view_name(name) == expected


@pytest.mark.parametrize("name", ["", " \t\n", "x" * 101])
def test_invalid_names_fail_at_requests_and_normalization(name: str) -> None:
    with pytest.raises(ValueError):
        normalize_view_name(name)
    with pytest.raises(ValidationError):
        SaveViewRequest(name=name, definition=_definition())
    with pytest.raises(ValidationError):
        ShareViewRequest(private_view_id="a" * 32, expected_revision=1, name=name, operation_id="b" * 32)


def test_records_keep_display_case_and_default_existing_records_to_private() -> None:
    saved = SavedView(id="a" * 32, name="  Large Orders\t", revision=1, definition=_definition())
    assert saved.name == "Large Orders"
    assert saved.kind == "private"
    assert saved.model_dump(mode="json")["kind"] == "private"
    assert SavedView.model_validate_json(saved.model_dump_json()) == saved
    shared = SavedView.model_validate({**saved.model_dump(), "kind": "shared"})
    assert shared.kind == "shared"
    assert shared.definition == saved.definition
    assert shared.id == saved.id


@pytest.mark.parametrize("kind", ["private", "shared"])
def test_active_references_round_trip_only_record_identity(kind: str) -> None:
    payload = {"kind": kind, "id": "a" * 32, "revision": 3}
    reference = ViewReference.model_validate_json(json.dumps(payload))
    assert reference.model_dump(mode="json") == payload


@pytest.mark.parametrize(
    "invalid",
    [
        {"kind": "public"},
        {"kind": None},
        {"id": "not-a-view-id"},
        {"id": "A" * 32},
        {"revision": 0},
        {"revision": -1},
        {"user_id": "somebody-else"},
        {"file_id": "F2"},
    ],
)
def test_active_references_reject_invalid_identity_or_scope(invalid: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ViewReference.model_validate({"kind": "shared", "id": "a" * 32, "revision": 1, **invalid})


def test_share_and_copy_requests_reference_persisted_revisions() -> None:
    shared = ShareViewRequest(
        private_view_id="a" * 32, expected_revision=7, name="  Shared Orders  ", operation_id="b" * 32
    )
    assert shared.model_dump(mode="json") == {
        "private_view_id": "a" * 32,
        "expected_revision": 7,
        "name": "Shared Orders",
        "operation_id": "b" * 32,
    }
    copied = CopyToPrivateRequest(shared_view_id="c" * 32, expected_revision=4)
    assert copied.model_dump(mode="json") == {"shared_view_id": "c" * 32, "expected_revision": 4}


@pytest.mark.parametrize("field", ["team_id", "user_id", "file_id", "channel_id", "thread_ts", "definition"])
def test_copy_requests_reject_caller_owned_scope_destinations_or_definitions(field: str) -> None:
    with pytest.raises(ValidationError):
        ShareViewRequest.model_validate(
            {
                "private_view_id": "a" * 32,
                "expected_revision": 1,
                "name": "Shared",
                "operation_id": "b" * 32,
                field: "forged",
            }
        )
    with pytest.raises(ValidationError):
        CopyToPrivateRequest.model_validate({"shared_view_id": "c" * 32, "expected_revision": 1, field: "forged"})


@pytest.mark.parametrize("invalid", [{"expected_revision": 0}, {"private_view_id": "bad"}, {"operation_id": "bad"}])
def test_share_requests_require_valid_source_revision_and_operation_id(invalid: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ShareViewRequest.model_validate(
            {
                "private_view_id": "a" * 32,
                "expected_revision": 1,
                "name": "Shared",
                "operation_id": "b" * 32,
                **invalid,
            }
        )


def test_shared_updates_require_an_existing_record_and_revision() -> None:
    payload = {"name": "Renamed Shared", "definition": _definition().model_dump()}
    for missing in ({}, {"view_id": "a" * 32}, {"expected_revision": 1}):
        with pytest.raises(ValidationError):
            UpdateSharedViewRequest.model_validate({**payload, **missing})
    request = UpdateSharedViewRequest.model_validate({**payload, "view_id": "a" * 32, "expected_revision": 5})
    assert request.name == "Renamed Shared"
    assert request.expected_revision == 5


@pytest.mark.parametrize("file_id", ["db:warehouse", "db:starrocks:warehouse"])
def test_file_sources_cannot_claim_database_scope_keys(file_id: str) -> None:
    with pytest.raises(ValidationError, match="database"):
        SavedSource(file_id=file_id)


def _definition() -> SavedViewDefinition:
    return SavedViewDefinition(source=SavedSource(file_id="F1"), sql="SELECT * FROM data")
