"""Synthetic database-reader Item Work Object metadata and validation helpers.

Builds public unfurl and per-click `entity.presentDetails` payloads for
`DB_READER_REF_TYPE` (`reader`) without exposing SQL, endpoints, or
credentials, and checks clicked cards against the canonical `/reader` URL.
"""

from typing import Any

from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.embed_metadata import embed_attributes
from rowside.slack.work_object_details import database_reader_entity_url, embed_preview_url

DB_READER_ENTITY_ID = "reader"
DB_READER_REF_TYPE = "rowside_db_reader"
_ITEM_TYPE = "slack#/entities/item"


class InvalidReaderCardError(ValueError):
    """Raised when a clicked Item Work Object does not match Rowside's database reader card."""


def database_reader_card_metadata(viewer_origin: str) -> dict[str, Any]:
    """Build public unfurl metadata (`{"entities": [...]}`) for the database reader Item card.

    Contains no preview ticket, SQL, database endpoint, or credentials. Raises
    `ValueError` if `viewer_origin` is invalid.
    """
    return {"entities": [_entity(viewer_origin)]}


def database_reader_details_metadata(opened: WorkObjectOpen, viewer_origin: str, ticket: str) -> dict[str, Any]:
    """Build per-click `entity.presentDetails` metadata for an authorized database reader click.

    Validates `opened` with `require_database_reader_card` and returns a single
    `slack#/entities/item` object carrying an embed `preview_url` for `ticket`.
    Raises `InvalidReaderCardError` on card mismatch, or `ValueError` if
    `viewer_origin` or `ticket` is invalid.
    """
    require_database_reader_card(opened, viewer_origin)
    return _entity(viewer_origin, preview_url=embed_preview_url(viewer_origin, ticket))


def require_database_reader_card(opened: WorkObjectOpen, viewer_origin: str) -> None:
    """Verify that `opened` matches Rowside's database reader ref and canonical `/reader` URL.

    Raises:
        InvalidReaderCardError: If entity type, entity ID, or canonical URL mismatches.
        ValueError: If `viewer_origin` is invalid.
    """
    if (
        opened.entity_type != DB_READER_REF_TYPE
        or opened.entity_id != DB_READER_ENTITY_ID
        or opened.entity_url != database_reader_entity_url(viewer_origin)
    ):
        raise InvalidReaderCardError("Work Object does not match the Rowside database reader")


def _entity(viewer_origin: str, *, preview_url: str | None = None) -> dict[str, Any]:
    """Keep the unfurl and opened flexpane metadata aligned."""
    return {
        "url": database_reader_entity_url(viewer_origin),
        "external_ref": {"id": DB_READER_ENTITY_ID, "type": DB_READER_REF_TYPE},
        "entity_type": _ITEM_TYPE,
        "entity_payload": {
            "attributes": embed_attributes("Database Reader", display_type="Data Reader", preview_url=preview_url),
            "custom_fields": [{"key": "source", "label": "Source", "type": "string", "value": "Configured databases"}],
        },
    }
