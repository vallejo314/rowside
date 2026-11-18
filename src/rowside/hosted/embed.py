"""Serve the ticketed Work Object iframe and its public frontend assets."""

import json
import logging
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp

from rowside.auth.viewer_sessions import InvalidLaunchTicket, ViewerSessions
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
    """Serve the viewer only while its one-time launch ticket is pending."""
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
    async def embed(ticket: str = Query(min_length=1, max_length=256)) -> FileResponse:
        """Validate the pending ticket without consuming its browser exchange."""
        try:
            sessions.inspect_launch(ticket)
        except InvalidLaunchTicket as error:
            raise HTTPException(status_code=403, detail="Invalid or expired viewer launch") from error
        policy = (
            "default-src 'none'; "
            f"script-src {viewer_origin}; "
            f"style-src {viewer_origin} 'unsafe-inline'; "
            f"connect-src {viewer_origin}; "
            f"img-src {viewer_origin} data:; "
            f"font-src {viewer_origin} data:; "
            "base-uri 'none'; form-action 'none'; report-uri /embed/csp-report"
        )
        # Temporarily report framing violations while investigating Slack's mobile frame origins.
        framing_report = f"frame-ancestors {SLACK_FRAME_ANCESTORS}; report-uri /embed/csp-report"
        return FileResponse(
            index,
            media_type="text/html",
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": policy,
                "Content-Security-Policy-Report-Only": framing_report,
            },
        )

    return router


def create_embed_assets_app(frontend_dist: Path) -> ASGIApp:
    """Allow Slack's opaque-origin iframe to load the Vite module bundle."""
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
