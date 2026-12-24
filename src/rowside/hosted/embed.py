"""Iframe HTML routes (`create_embed_router`) and static-asset app (`create_embed_assets_app`) for Slack embeds.

Serves the built Vite frontend for `/embed/viewer` (inside Slack's Work Object
iframe) and the public `/reader` landing page, enforces strict CSP policies,
and logs sanitized CSP violation reports without recording launch URLs.
"""

import json
import logging
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp

from rowside.auth.viewer_sessions import InvalidLaunchTicketError, ViewerSessions
from rowside.slack.embed_policy import SLACK_FRAME_ANCESTORS

_LOGGER = logging.getLogger(__name__)
_MAX_CSP_REPORT_BYTES = 16 * 1024

type _CspDirective = Literal[
    "default-src",
    "frame-ancestors",
    "script-src",
    "script-src-elem",
    "script-src-attr",
    "style-src",
    "style-src-elem",
    "style-src-attr",
    "connect-src",
    "img-src",
    "font-src",
    "base-uri",
    "form-action",
]


class _CspViolation(BaseModel):
    effective_directive: _CspDirective = Field(alias="effective-directive")
    blocked_uri: str = Field(default="", alias="blocked-uri", max_length=4096)
    disposition: Literal["enforce", "report"] = "enforce"


class _CspReport(BaseModel):
    violation: _CspViolation = Field(alias="csp-report")


def create_embed_router(sessions: ViewerSessions, frontend_dist: Path, viewer_origin: str) -> APIRouter:
    """Build `/embed/viewer`, `/reader`, and `/embed/csp-report` routes.

    Requires `frontend_dist / "index.html"` to exist at startup (raises
    `FileNotFoundError` if the frontend hasn't been built).

    - `GET /embed/viewer`: checks the launch ticket via `inspect_launch`
      without consuming it, returning `index.html` with HTTP 200 if valid or
      HTTP 403 so the frontend can show its expiry/recovery UI. Sends
      `frame-ancestors` for Slack's desktop/mobile origins, `no-store`, and
      `no-referrer`.
    - `GET /reader`: serves `index.html` as a public landing page with
      `connect-src 'none'` and `frame-ancestors 'none'`.
    - `POST /embed/csp-report`: caps bodies at 16 KiB (HTTP 413), ignores
      invalid payloads with 204, and logs only the validated directive,
      origin-only `blocked_origin` (paths/queries/credentials stripped), and
      disposition.
    """
    index = frontend_dist / "index.html"
    if not index.is_file():
        raise FileNotFoundError("Build the frontend before serving the Slack iframe")
    router = APIRouter()

    @router.post("/embed/csp-report", status_code=204)
    async def report_csp_violation(request: Request) -> Response:
        """Log CSP failures without logging launch URLs."""
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > _MAX_CSP_REPORT_BYTES:
                raise HTTPException(status_code=413, detail="CSP report is too large")
            body.extend(chunk)
        try:
            violation = _CspReport.model_validate_json(body).violation
        except ValidationError:
            return Response(status_code=204)
        _LOGGER.info(
            "viewer_csp_violation directive=%s blocked_origin=%s disposition=%s",
            json.dumps(violation.effective_directive),
            json.dumps(_reported_origin(violation.blocked_uri)),
            violation.disposition,
        )
        return Response(status_code=204)

    @router.get("/reader")
    async def reader_entry() -> FileResponse:
        """Serve a public landing page for the Work Object's app URL."""
        policy = (
            "default-src 'none'; "
            f"script-src {viewer_origin}; "
            f"style-src {viewer_origin} 'unsafe-inline'; "
            f"img-src {viewer_origin} data:; "
            f"font-src {viewer_origin} data:; "
            "connect-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        )
        return FileResponse(
            index,
            media_type="text/html",
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "Content-Security-Policy": policy},
        )

    @router.get("/embed/viewer")
    async def embed(ticket: str | None = None) -> FileResponse:
        """Serve the viewer or its recovery UI without consuming a launch ticket."""
        status_code = 200
        try:
            sessions.inspect_launch(ticket or "")
        except InvalidLaunchTicketError:
            status_code = 403
        policy = (
            "default-src 'none'; "
            f"script-src {viewer_origin}; "
            f"style-src {viewer_origin} 'unsafe-inline'; "
            f"connect-src {viewer_origin}; "
            f"img-src {viewer_origin} data:; "
            f"font-src {viewer_origin} data:; "
            "base-uri 'none'; form-action 'none'; "
            f"frame-ancestors {SLACK_FRAME_ANCESTORS}; report-uri /embed/csp-report"
        )
        return FileResponse(
            index,
            media_type="text/html",
            status_code=status_code,
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": policy,
            },
        )

    return router


def create_embed_assets_app(frontend_dist: Path) -> ASGIApp:
    """Serve `frontend_dist / "assets"` with read-only CORS for Slack's opaque iframe.

    Allows `GET` requests from `allow_origins=["null"]` without credentials so
    sandboxed Slack iframes can fetch Vite ES module chunks and stylesheets.
    """
    return CORSMiddleware(
        StaticFiles(directory=frontend_dist / "assets"),
        allow_origins=["null"],
        allow_methods=["GET"],
        allow_headers=[],
        allow_credentials=False,
    )


def _reported_origin(blocked_uri: str) -> str:
    """Discard paths, credentials, and query strings from browser reports."""
    try:
        parts = urlsplit(blocked_uri)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return "unknown"
    if parts.scheme not in ("http", "https") or host is None:
        return "unknown"
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}" + (f":{port}" if port is not None else "")
