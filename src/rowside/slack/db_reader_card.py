"""Build and validate the synthetic database-reader Item Work Object."""

from typing import Any

from rowside.domain.work_object_open import WorkObjectOpen
from rowside.slack.work_object_details import database_reader_entity_url, embed_preview_url

DB_READER_ENTITY_ID = "reader"
DB_READER_REF_TYPE = "rowside_db_reader"
_ITEM_TYPE = "slack#/entities/item"


class InvalidReaderCard(ValueError):
    """Report an Item click that does not match Rowside's reader card."""


def database_reader_card_metadata(viewer_origin: str) -> dict[str, Any]:
    """Create a public card with no SQL, DB endpoint, or credentials."""
    return {"entities": [_entity(viewer_origin)]}


def database_reader_details_metadata(opened: WorkObjectOpen, viewer_origin: str, ticket: str) -> dict[str, Any]:
    """Present an authorized per-click embed URL in the reader Item."""
    require_database_reader_card(opened, viewer_origin)
    entity = _entity(viewer_origin)
    entity["entity_payload"]["attributes"]["full_size_preview"]["preview_url"] = embed_preview_url(
        viewer_origin, ticket
    )
    return entity


def require_database_reader_card(opened: WorkObjectOpen, viewer_origin: str) -> None:
    """Reject another entity reference or a mismatched canonical URL."""
    if (
        opened.entity_type != DB_READER_REF_TYPE
        or opened.entity_id != DB_READER_ENTITY_ID
        or opened.entity_url != database_reader_entity_url(viewer_origin)
    ):
        raise InvalidReaderCard("Work Object does not match the Rowside database reader")


def _entity(viewer_origin: str) -> dict[str, Any]:
    """Keep the unfurl and opened flexpane metadata aligned."""
    return {
        "url": database_reader_entity_url(viewer_origin),
        "external_ref": {"id": DB_READER_ENTITY_ID, "type": DB_READER_REF_TYPE},
        "entity_type": _ITEM_TYPE,
        "entity_payload": {
            "attributes": {
                "title": {"text": "Rowside SQL Reader"},
                "display_type": "Data Reader",
                "product_name": "Rowside",
                "full_size_preview": {"is_supported": True, "mime_type": "application/vnd.slack-embed"},
            },
            "custom_fields": [{"key": "source", "label": "Source", "type": "string", "value": "Configured databases"}],
        },
    }
