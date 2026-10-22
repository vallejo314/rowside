"""Build Work Object file metadata and per-click embed URLs."""

from typing import Any
from urllib.parse import quote, urlsplit

from rowside.domain.authorized_file import AuthorizedSlackFile
from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.file_access import APP_FILE_REF_TYPE

_PRODUCT_NAME = "Rowside"
_EMBED_MIME_TYPE = "application/vnd.slack-embed"


class InvalidFileCard(ValueError):
    """Report a Work Object click that does not match this app's file card."""


def file_entity_url(viewer_origin: str, file_id: str) -> str:
    """Identify a Slack file card without putting credentials in its public URL."""
    if not file_id:
        raise ValueError("File ID is required")
    return f"{_validated_origin(viewer_origin)}/files/{quote(file_id, safe='')}"


def database_reader_entity_url(viewer_origin: str) -> str:
    """Identify a Rowside database reader independently of any Slack file."""
    return f"{_validated_origin(viewer_origin)}/reader"


def embed_preview_url(viewer_origin: str, ticket: str) -> str:
    """Place one short-lived launch ticket in the per-click iframe URL."""
    if not ticket or len(ticket) > 256:
        raise ValueError("Viewer launch ticket is invalid")
    return f"{_validated_origin(viewer_origin)}/embed/viewer?ticket={quote(ticket, safe='')}"


def require_file_card(opened: WorkObjectOpen, viewer_origin: str) -> str:
    """Check the clicked entity against the card URL this app generates.

    Returns:
        The validated entity URL.

    Raises:
        InvalidFileCard: If the click refers to another card or entity type.
    """
    expected_url = file_entity_url(viewer_origin, opened.entity_id)
    if opened.entity_type != APP_FILE_REF_TYPE or opened.entity_url != expected_url:
        raise InvalidFileCard("Work Object does not match this app's file card")
    return expected_url


def file_card_metadata(viewer_origin: str, file_id: str, filename: str) -> dict[str, Any]:
    """Build file-card metadata with embed support and no viewer ticket."""
    if not filename:
        raise ValueError("File name is required")
    return {
        "entities": [
            {
                "url": file_entity_url(viewer_origin, file_id),
                "external_ref": {"id": file_id, "type": APP_FILE_REF_TYPE},
                "entity_type": "slack#/entities/file",
                "entity_payload": {
                    "attributes": {
                        "title": {"text": filename},
                        "product_name": _PRODUCT_NAME,
                        "full_size_preview": {"is_supported": True, "mime_type": _EMBED_MIME_TYPE},
                    },
                    "fields": {},
                },
            }
        ]
    }


def file_details_metadata(
    opened: WorkObjectOpen, file: AuthorizedSlackFile, viewer_origin: str, ticket: str
) -> dict[str, Any]:
    """Return per-viewer metadata only for the card and file that were checked.

    Raises:
        ValueError: If the click and authorized file refer to different users or entities.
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
            "attributes": {
                "title": {"text": file.filename},
                "product_name": _PRODUCT_NAME,
                "full_size_preview": {
                    "is_supported": True,
                    "mime_type": _EMBED_MIME_TYPE,
                    "preview_url": embed_preview_url(viewer_origin, ticket),
                },
            },
            "fields": {},
        },
    }


def _validated_origin(viewer_origin: str) -> str:
    """Check the origin's URL form; public reachability is checked at deployment."""
    try:
        parts = urlsplit(viewer_origin)
        host = parts.hostname
        valid = (
            parts.scheme == "https"
            and host is not None
            and parts.path in ("", "/")
            and not parts.query
            and not parts.fragment
            and parts.username is None
            and parts.password is None
            and parts.port in (None, 443)
            and host not in ("slack.com", "slack-gov.com", "slack-mcps.com")
            and not host.endswith((".slack.com", ".slack-gov.com", ".slack-mcps.com"))
        )
    except ValueError as error:
        raise ValueError("Viewer origin must be an HTTPS origin outside Slack's domains") from error
    if not valid:
        raise ValueError("Viewer origin must be an HTTPS origin outside Slack's domains")
    return viewer_origin.rstrip("/")
