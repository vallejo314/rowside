"""Translate export preparation failures and serve HTTP download responses."""

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import HTTPException, Response

from rowside.domain.export import EXPORT_FILE_SPECS, ExportFormat
from rowside.domain.export_download import ExportDownloadCapacityError, ExportSupersededError, ExportTooLargeError


@contextmanager
def export_preparation_errors(
    *,
    size_detail: str,
    capacity_detail: str = "Too many pending downloads; retry",
    superseded_detail: str = "Query or export was replaced; retry",
) -> Iterator[None]:
    """Map ticket capacity, size, and replacement failures to HTTP errors using the supplied details.

    Args:
        size_detail: Message for an export exceeding the byte limit.
        capacity_detail: Message when pending downloads exhaust capacity.
        superseded_detail: Message when the result or export was replaced.
    """
    try:
        yield
    except ExportDownloadCapacityError as error:
        raise HTTPException(status_code=503, detail=capacity_detail) from error
    except ExportTooLargeError as error:
        raise HTTPException(status_code=413, detail=size_detail) from error
    except ExportSupersededError as error:
        raise HTTPException(status_code=409, detail=superseded_detail) from error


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
