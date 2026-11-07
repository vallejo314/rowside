"""Expose one-time launch exchange and viewer-session lookup routes."""

from fastapi import APIRouter, Header, HTTPException, Response
from fastapi.responses import JSONResponse

from rowside.auth.models import LaunchCapacityResponse, LaunchExchangeRequest, ViewerSessionCredentials
from rowside.auth.viewer_sessions import (
    DatabaseSessionIdentity,
    InvalidLaunchTicket,
    InvalidViewerSession,
    ViewerCapacityError,
    ViewerSessionIdentity,
    ViewerSessions,
)
from rowside.domain.viewer_scope import DatabaseViewerScope, ViewerScope


def create_viewer_auth_router(sessions: ViewerSessions, *, prefix: str = "/api/viewer") -> APIRouter:
    """Build routes for exchanging tickets and looking up session scope.

    Args:
        sessions: Launch and session store; state is process-local.
        prefix: Route prefix when mounted directly or inside a viewer sub-app.

    Returns:
        Routes for exchanging a launch ticket and looking up bearer-session scope.
    """
    router = APIRouter(prefix=prefix, tags=["viewer-auth"])

    @router.post(
        "/session", response_model=ViewerSessionCredentials, responses={503: {"model": LaunchCapacityResponse}}
    )
    async def exchange_launch(
        request: LaunchExchangeRequest, response: Response
    ) -> ViewerSessionCredentials | JSONResponse:
        """Consume a one-time launch without returning its token in a URL."""
        try:
            credentials = sessions.exchange(request.ticket)
        except InvalidLaunchTicket as error:
            raise HTTPException(status_code=401, detail="Invalid or expired viewer launch") from error
        except ViewerCapacityError:
            return JSONResponse(
                status_code=503,
                content=LaunchCapacityResponse().model_dump(),
                headers={"Retry-After": "1", "Cache-Control": "no-store"},
            )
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
    """Authenticate the common one-time ticket and live bearer transport."""
    if authorization is None:
        raise HTTPException(status_code=401, detail="Viewer session required", headers={"WWW-Authenticate": "Bearer"})
    scheme, separator, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator or not token or " " in token:
        raise HTTPException(status_code=401, detail="Viewer session required", headers={"WWW-Authenticate": "Bearer"})
    try:
        return sessions.authenticate_identity(token)
    except InvalidViewerSession as error:
        raise HTTPException(
            status_code=401, detail="Invalid or expired viewer session", headers={"WWW-Authenticate": "Bearer"}
        ) from error
