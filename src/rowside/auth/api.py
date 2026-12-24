"""FastAPI viewer-auth routes and bearer-session dependencies.

Mounts one-time launch ticket exchange, cookie-backed browser recovery, and
session inspection via `create_viewer_auth_router`, alongside FastAPI header
helpers (`viewer_scope_from_authorization`, `viewer_identity_from_authorization`,
`database_identity_from_authorization`, and
`any_viewer_identity_from_authorization`).
"""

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
    """Build launch-exchange, browser-recovery, and session-lookup routes.

    Validates `viewer_origin` as a URL when set and mounts three routes:

    - `POST /session`: consumes a one-time launch ticket (HTTP 401 if invalid
      or expired; HTTP 503 with `Retry-After: 1` and `LaunchCapacityResponse`
      on `ViewerCapacityError`, leaving the ticket unused). Sets
      `Cache-Control: no-store` on 200 and 503 responses. When `viewer_origin`
      is configured and matches `Origin`, sets a launch-scoped
      `__Secure-rowside-session` cookie (`Secure`, `HttpOnly`, `SameSite=None`,
      `Partitioned`) expiring at the session's original `expires_at`.
    - `POST /session/{reference}/resume`: requires `viewer_origin` to be
      configured and match `Origin` (HTTP 403 otherwise) and recovers the
      session's bearer from the `__Secure-rowside-session` cookie without
      extending expiry (HTTP 401 if expired or mismatched). Sets
      `Cache-Control: no-store` on all handler responses (200, 401, 403).
    - `GET /session`: returns the live `ViewerScope` or `DatabaseViewerScope`
      for a valid bearer token with `Cache-Control: no-store`.

    Args:
        sessions: Process-local launch and session store.
        prefix: Route prefix when mounted directly or inside a viewer sub-app.
        viewer_origin: HTTPS origin allowed to set and use browser recovery
            cookies. Omit for bearer-only launches.

    Returns:
        FastAPI router exposing launch exchange, recovery, and scope lookup.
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
    """Authenticate a file-viewer bearer header and return its `ViewerScope`.

    Raises HTTP 401 (`WWW-Authenticate: Bearer`) when missing, malformed, or
    expired, or HTTP 403 when the token belongs to a database session.
    """
    return viewer_identity_from_authorization(authorization, sessions).scope


def viewer_identity_from_authorization(authorization: str | None, sessions: ViewerSessions) -> ViewerSessionIdentity:
    """Authenticate a file-viewer bearer header and return its full session identity.

    Raises HTTP 401 on invalid or expired credentials, or HTTP 403 for database
    sessions.
    """
    identity = any_viewer_identity_from_authorization(authorization, sessions)
    if not isinstance(identity, ViewerSessionIdentity):
        raise HTTPException(status_code=403, detail="Viewer session belongs to another source type")
    return identity


def database_identity_from_authorization(
    authorization: str | None, sessions: ViewerSessions
) -> DatabaseSessionIdentity:
    """Authenticate a database-viewer bearer header and return its session identity.

    Raises HTTP 401 on invalid or expired credentials, or HTTP 403 for file
    sessions.
    """
    identity = any_viewer_identity_from_authorization(authorization, sessions)
    if not isinstance(identity, DatabaseSessionIdentity):
        raise HTTPException(status_code=403, detail="Viewer session belongs to another source type")
    return identity


def any_viewer_identity_from_authorization(
    authorization: str | None, sessions: ViewerSessions
) -> ViewerSessionIdentity | DatabaseSessionIdentity:
    """Parse an `Authorization: Bearer <token>` header and authenticate either session kind.

    Rejects missing headers, non-Bearer schemes, tokens containing spaces, or
    unknown and expired sessions with HTTP 401 and `WWW-Authenticate: Bearer`.
    """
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
