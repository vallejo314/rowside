"""HTTP helpers (`export_preparation_errors`, `export_download_response`) for query exports.

Local demo, file-viewer, and database-viewer routes share these so export
failures map to consistent status codes and downloads include no-store/nosniff
headers.
"""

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
    """Turn export-preparation domain errors into FastAPI HTTP exceptions.

    Maps `ExportDownloadCapacityError` to 503, `ExportTooLargeError` to 413,
    and `ExportSupersededError` to 409, using the supplied detail strings. Any
    other exception passes through unchanged.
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
    """Return a file download response for `query-result.<ext>`.

    Sets `Cache-Control: no-store`, `Referrer-Policy: no-referrer`, and
    `X-Content-Type-Options: nosniff` so exported query data isn't cached,
    sniffed, or leaked through referrers.
    """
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
