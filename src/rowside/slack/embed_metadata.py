"""Shared Slack Work Object `attributes` builder (`embed_attributes`).

Produces the title, `Rowside` product name, optional display type, and
`application/vnd.slack-embed` preview block shared by file, reader, and
shared-view cards.
"""

from typing import Any

_PRODUCT_NAME = "Rowside"
_EMBED_MIME_TYPE = "application/vnd.slack-embed"


def embed_attributes(title: str, *, display_type: str | None = None, preview_url: str | None = None) -> dict[str, Any]:
    """Build a Slack Work Object `attributes` dict with embed preview metadata.

    Omits `display_type` when `None` and omits `preview_url` when `None` (for
    public unfurl cards before per-click authorization).
    """
    attributes: dict[str, Any] = {"title": {"text": title}}
    if display_type is not None:
        attributes["display_type"] = display_type
    attributes["product_name"] = _PRODUCT_NAME
    preview: dict[str, Any] = {"is_supported": True, "mime_type": _EMBED_MIME_TYPE}
    if preview_url is not None:
        preview["preview_url"] = preview_url
    attributes["full_size_preview"] = preview
    return attributes
