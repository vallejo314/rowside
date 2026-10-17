"""Serve prepared export bytes with consistent HTTP download headers."""

from fastapi import Response

from slack_parquet_viewer.domain.export import EXPORT_FILE_SPECS, ExportFormat


def export_download_response(format: ExportFormat, content: bytes) -> Response:
    """Return an attachment response with no-store and no-sniff headers."""
    spec = EXPORT_FILE_SPECS[format]
    return Response(
        content=content,
        media_type=spec.media_type,
        headers={
            "Content-Disposition": f'attachment; filename="query-result.{spec.extension}"',
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )
