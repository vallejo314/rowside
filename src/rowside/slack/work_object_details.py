"""Work Object card URL, embed-URL, and metadata builders.

Generates canonical public URLs and unfurl payloads without credentials,
validates clicked file cards against expected URLs, and builds per-click
embed preview URLs carrying one-time launch tickets.
"""

from typing import Any
from urllib.parse import quote

from rowside.auth.viewer_sessions import launch_reference
from rowside.domain.authorized_file import AuthorizedSlackFile
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.embed_metadata import embed_attributes
from rowside.slack.embed_policy import validate_viewer_origin
from rowside.slack.file_access import APP_FILE_REF_TYPE


class InvalidFileCardError(ValueError):
    """Raised when a Work Object click does not match the expected Rowside card."""


def file_entity_url(viewer_origin: str, file_id: str) -> str:
    """Return the public file-card URL `<origin>/files/<file_id>` with no credentials.

    Raises `ValueError` if `file_id` is empty or `viewer_origin` is invalid.
    """
    if not file_id:
        raise ValueError("File ID is required")
    return f"{validate_viewer_origin(viewer_origin)}/files/{quote(file_id, safe='')}"


def database_reader_entity_url(viewer_origin: str) -> str:
    """Return the canonical database-reader card URL `<origin>/reader`.

    Raises `ValueError` if `viewer_origin` is invalid.
    """
    return f"{validate_viewer_origin(viewer_origin)}/reader"


def embed_preview_url(viewer_origin: str, ticket: str) -> str:
    """Build the per-click iframe URL `<origin>/embed/viewer?ticket=...&launch=...`.

    Requires a non-empty `ticket` of at most 256 characters and a valid
    `viewer_origin`; raises `ValueError` otherwise.
    """
    if not ticket or len(ticket) > 256:
        raise ValueError("Viewer launch ticket is invalid")
    return (
        f"{validate_viewer_origin(viewer_origin)}/embed/viewer?ticket={quote(ticket, safe='')}"
        f"&launch={launch_reference(ticket)}"
    )


def require_file_card(opened: WorkObjectOpen, viewer_origin: str) -> str:
    """Verify `opened` matches `APP_FILE_REF_TYPE` and `file_entity_url(...)`, returning that URL.

    Raises:
        InvalidFileCardError: If entity type or entity URL does not match.
        ValueError: If `viewer_origin` or `opened.entity_id` is invalid.
    """
    expected_url = file_entity_url(viewer_origin, opened.entity_id)
    if opened.entity_type != APP_FILE_REF_TYPE or opened.entity_url != expected_url:
        raise InvalidFileCardError("Work Object does not match this app's file card")
    return expected_url


def file_card_metadata(viewer_origin: str, file_id: str, filename: str) -> dict[str, Any]:
    """Build public `slack#/entities/file` unfurl metadata (`{"entities": [...]}`) without a preview ticket.

    Raises `ValueError` if `filename` or `file_id` is empty or `viewer_origin`
    is invalid.
    """
    if not filename:
        raise ValueError("File name is required")
    return {
        "entities": [
            {
                "url": file_entity_url(viewer_origin, file_id),
                "external_ref": {"id": file_id, "type": APP_FILE_REF_TYPE},
                "entity_type": "slack#/entities/file",
                "entity_payload": {
                    "attributes": embed_attributes(filename),
                    "fields": {},
                },
            }
        ]
    }


def file_details_metadata(
    opened: WorkObjectOpen, file: AuthorizedSlackFile, viewer_origin: str, ticket: str
) -> dict[str, Any]:
    """Build per-click `entity.presentDetails` metadata for an authorized file click.

    Validates the card via `require_file_card` and verifies `opened` matches
    `file.scope` (`file_id`, `team_id`, and `user_id`) before embedding
    `ticket` in `preview_url`.

    Raises:
        InvalidFileCardError: If `opened` does not match this app's file card.
        ValueError: If `opened` and `file.scope` differ, or `viewer_origin` or
            `ticket` is invalid.
    """
    scope = file.scope
    expected_url = require_file_card(opened, viewer_origin)
    if opened.entity_id != scope.file_id or opened.team_id != scope.team_id or opened.user_id != scope.user_id:
        raise ValueError("Work Object context does not match the authorized file")
    return {
        "entity_type": "slack#/entities/file",
        "url": expected_url,
        "external_ref": {"id": scope.file_id, "type": APP_FILE_REF_TYPE},
        "entity_payload": {
            "attributes": embed_attributes(file.filename, preview_url=embed_preview_url(viewer_origin, ticket)),
            "fields": {},
        },
    }
