"""Expose one-time launch exchange, browser recovery, and bearer lookup."""

from datetime import UTC, datetime

from fastapi import APIRouter, Header, HTTPException, Path, Request, Response
from fastapi.responses import JSONResponse
from pydantic import HttpUrl

from rowside.auth.models import LaunchCapacityResponse, LaunchExchangeRequest, ViewerSessionCredentials
from rowside.auth.viewer_sessions import (
    DatabaseSessionIdentity,
    InvalidLaunchTicketError,
    InvalidViewerSessionError,
    ViewerCapacityError,
    ViewerSessionIdentity,
    ViewerSessions,
)
from rowside.domain.viewer_scope import DatabaseViewerScope, ViewerScope

_RESUME_COOKIE = "__Secure-rowside-session"


def create_viewer_auth_router(
    sessions: ViewerSessions, *, prefix: str = "/api/viewer", viewer_origin: str | None = None
) -> APIRouter:
    """Build launch exchange, browser recovery, and session lookup routes.

    Args:
        sessions: Launch and session store; state is process-local.
        prefix: Route prefix when mounted directly or inside a viewer sub-app.
        viewer_origin: HTTPS origin allowed to establish and resume browser sessions.
            Omit it to retain bearer-only launches.

    Returns:
        Routes for one-time exchange, fixed-expiry recovery, and bearer-session scope.
    """
    if viewer_origin is not None:
        viewer_origin = str(HttpUrl(viewer_origin)).rstrip("/")
    router = APIRouter(prefix=prefix, tags=["viewer-auth"])

    @router.post(
        "/session", response_model=ViewerSessionCredentials, responses={503: {"model": LaunchCapacityResponse}}
    )
    async def exchange_launch(
        request: LaunchExchangeRequest, response: Response, http_request: Request
    ) -> ViewerSessionCredentials | JSONResponse:
        """Consume a one-time launch without returning its token in a URL."""
        try:
            credentials = sessions.exchange(request.ticket)
        except InvalidLaunchTicketError as error:
            raise HTTPException(status_code=401, detail="Invalid or expired viewer launch") from error
        except ViewerCapacityError:
            return JSONResponse(
                status_code=503,
                content=LaunchCapacityResponse().model_dump(),
                headers={"Retry-After": "1", "Cache-Control": "no-store"},
            )
        response.headers["Cache-Control"] = "no-store"
        if viewer_origin is not None and http_request.headers.get("origin") == viewer_origin:
            path = f"{http_request.scope.get('root_path', '')}{prefix}/session/{credentials.launch_reference}/"
            _set_resume_cookie(response, credentials, path)
        return credentials

    @router.post("/session/{reference}/resume", response_model=ViewerSessionCredentials)
    async def resume_session(
        request: Request,
        response: Response,
        reference: str = Path(pattern=r"^[a-f0-9]{64}$"),
    ) -> ViewerSessionCredentials:
        """Require the Rowside origin and this launch's HttpOnly cookie to recover its bearer."""
        if viewer_origin is None or request.headers.get("origin") != viewer_origin:
            raise HTTPException(
                status_code=403,
                detail="Viewer recovery requires the Rowside origin",
                headers={"Cache-Control": "no-store"},
            )
        try:
            credentials = sessions.resume(reference, request.cookies.get(_RESUME_COOKIE, ""))
        except InvalidViewerSessionError as error:
            raise HTTPException(
                status_code=401,
                detail="Invalid or expired viewer session",
                headers={"Cache-Control": "no-store"},
            ) from error
        response.headers["Cache-Control"] = "no-store"
        return credentials

    @router.get("/session")
    async def get_session(
        response: Response, authorization: str | None = Header(default=None)
    ) -> ViewerScope | DatabaseViewerScope:
        """Identify the scope of a live bearer credential."""
        scope = any_viewer_identity_from_authorization(authorization, sessions).scope
        response.headers["Cache-Control"] = "no-store"
        return scope

    return router


def viewer_scope_from_authorization(authorization: str | None, sessions: ViewerSessions) -> ViewerScope:
    """Require a bearer token before a viewer API uses its assigned worker scope.

    Raises:
        HTTPException: If the header has no live bearer session.
    """
    return viewer_identity_from_authorization(authorization, sessions).scope


def viewer_identity_from_authorization(authorization: str | None, sessions: ViewerSessions) -> ViewerSessionIdentity:
    """Require a bearer and return its launch identity with the worker scope."""
    identity = any_viewer_identity_from_authorization(authorization, sessions)
    if not isinstance(identity, ViewerSessionIdentity):
        raise HTTPException(status_code=403, detail="Viewer session belongs to another source type")
    return identity


def database_identity_from_authorization(
    authorization: str | None, sessions: ViewerSessions
) -> DatabaseSessionIdentity:
    """Require a database-reader bearer instead of a file session."""
    identity = any_viewer_identity_from_authorization(authorization, sessions)
    if not isinstance(identity, DatabaseSessionIdentity):
        raise HTTPException(status_code=403, detail="Viewer session belongs to another source type")
    return identity


def any_viewer_identity_from_authorization(
    authorization: str | None, sessions: ViewerSessions
) -> ViewerSessionIdentity | DatabaseSessionIdentity:
    """Authenticate a live bearer session for either source type."""
    if authorization is None:
        raise HTTPException(status_code=401, detail="Viewer session required", headers={"WWW-Authenticate": "Bearer"})
    scheme, separator, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator or not token or " " in token:
        raise HTTPException(status_code=401, detail="Viewer session required", headers={"WWW-Authenticate": "Bearer"})
    try:
        return sessions.authenticate_identity(token)
    except InvalidViewerSessionError as error:
        raise HTTPException(
            status_code=401, detail="Invalid or expired viewer session", headers={"WWW-Authenticate": "Bearer"}
        ) from error


def _set_resume_cookie(response: Response, credentials: ViewerSessionCredentials, path: str) -> None:
    """Set a launch-scoped recovery cookie with the original session expiry."""
    response.set_cookie(
        _RESUME_COOKIE,
        credentials.token,
        path=path,
        expires=datetime.fromtimestamp(credentials.expires_at, UTC),
        secure=True,
        httponly=True,
        samesite="none",
    )
    # Starlette's partitioned option requires Python 3.14; supported runtimes are 3.12 and 3.13.
    name, value = response.raw_headers[-1]
    response.raw_headers[-1] = (name, value + b"; Partitioned")
