"""Serve the ticketed Work Object iframe and its public frontend assets."""

from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp

from rowside.auth.viewer_sessions import InvalidLaunchTicket, ViewerSessions

SLACK_FRAME_ANCESTORS = "https://*.slack.com https://*.slack-gov.com https://*.slack-mcps.com"


def create_embed_router(sessions: ViewerSessions, frontend_dist: Path, viewer_origin: str) -> APIRouter:
    """Serve the viewer only while its one-time launch ticket is pending."""
    index = frontend_dist / "index.html"
    if not index.is_file():
        raise FileNotFoundError("Build the frontend before serving the Slack iframe")
    router = APIRouter()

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
            "base-uri 'none'; form-action 'none'; "
            f"frame-ancestors {SLACK_FRAME_ANCESTORS}"
        )
        return FileResponse(
            index,
            media_type="text/html",
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "Content-Security-Policy": policy},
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
