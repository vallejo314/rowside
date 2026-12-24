"""FastAPI application factory (`create_hosted_app`) for one Slack workspace's hosted pilot.

Wires Slack OAuth, signed Work Object events, file and database query routers,
saved views, viewer auth, and (when `frontend_dist` is supplied) the embedded
iframe HTML and static assets. Sets `allow_origins=["null"]` CORS on
`/api/viewer` for Slack's opaque-origin iframe, enforces POST body limits, logs
redacted route categories without ticket-bearing URLs, and closes workers, the
database client, and `ViewerStateStore` on shutdown.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from slack_sdk.web.async_client import AsyncWebClient
from starlette.middleware.base import RequestResponseEndpoint
from starlette.middleware.cors import CORSMiddleware

from rowside.async_cleanup import complete_cleanup
from rowside.auth.api import (
    create_viewer_auth_router,
    database_identity_from_authorization,
    viewer_identity_from_authorization,
    viewer_scope_from_authorization,
)
from rowside.auth.bolt_oauth import create_bolt_user_oauth
from rowside.auth.slack_oauth_api import create_slack_oauth_router
from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.db_resource import database_scope_key, load_database_resources
from rowside.domain.export import EXPORT_FILE_SPECS
from rowside.domain.viewer_launch import ViewerLaunchContext
from rowside.domain.viewer_scope import ViewerScope
from rowside.hosted.config import HostedPilotConfig
from rowside.hosted.db_client import DatabaseSupervisorClient
from rowside.hosted.db_query_api import DatabaseWorkerClient, create_database_query_router
from rowside.hosted.db_resource_api import create_database_resource_router
from rowside.hosted.embed import create_embed_assets_app, create_embed_router
from rowside.hosted.file_source import SlackFileDownload, SlackFilePreparer
from rowside.hosted.query_api import create_hosted_query_router
from rowside.hosted.query_manager import HostedQueryManager, PrivateWorkerClient
from rowside.hosted.request_limits import ViewerRequestLimitsMiddleware
from rowside.slack.bolt_events import create_work_object_bolt_app
from rowside.slack.events_api import create_slack_events_router
from rowside.slack.file_access import (
    SlackFileAccessDeniedError,
    SlackFileLookupUnavailableError,
    SlackUserReauthorizationRequiredError,
    UnsupportedSlackFileError,
    UserClientFactory,
    authorize_viewer_file,
)
from rowside.slack.file_download import download_slack_file_async
from rowside.slack.shared_views import SlackViewPublisher
from rowside.slack.work_object_handler import create_work_object_handler
from rowside.viewer_state.api import create_state_router
from rowside.viewer_state.publishing import ViewSharing
from rowside.viewer_state.store import ViewerStateStore
from rowside.worker.supervisor.client import SupervisorHttpClient

_LOGGER = logging.getLogger(__name__)
_HEALTH_HEADERS = {"Cache-Control": "no-store"}
_LANDING_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}
_LANDING_HTML = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>Rowside</title>
    <style>
      :root {
        color-scheme: dark;
        font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      }
      * { box-sizing: border-box; }
      html, body { height: 100%; margin: 0; background: #1a1d21; color: #f8f8f8; }
      main { min-height: 100dvh; padding: clamp(1rem, 2.5vw, 1.5rem); }
      .content { width: min(100%, 54rem); margin-inline: auto; }
      .eyebrow {
        margin: 0 0 0.5rem;
        color: #b9bbbe;
        font-size: 0.75rem;
        font-weight: 700;
        letter-spacing: 0.08em;
        text-transform: uppercase;
      }
      h1 { margin: 0 0 0.5rem; font-size: 1.5rem; line-height: 1.2; }
      .card {
        margin-top: 1rem;
        padding: 1rem;
        background: #222529;
        border: 0.0625rem solid #3d4044;
        border-radius: 0.5rem;
        line-height: 1.5;
      }
      .card p { margin: 0; }
      .card p + p { margin-top: 0.5rem; color: #b9bbbe; }
    </style>
  </head>
  <body>
    <main>
      <div class="content">
        <p class="eyebrow">Rowside</p>
        <h1>Slack Data Viewer</h1>
        <section class="card">
          <p>Rowside is running and ready for Slack.</p>
          <p>Open a file or database reader card in Slack to explore data, run SQL, and share views.</p>
        </section>
      </div>
    </main>
  </body>
</html>
"""


def create_hosted_app(
    config: HostedPilotConfig,
    *,
    oauth_client: AsyncWebClient | None = None,
    bot_client: AsyncWebClient | None = None,
    user_client_factory: UserClientFactory = AsyncWebClient,
    supervisor_client: PrivateWorkerClient | None = None,
    database_client: DatabaseWorkerClient | None = None,
    download: SlackFileDownload = download_slack_file_async,
    frontend_dist: Path | None = None,
) -> FastAPI:
    """Build the hosted FastAPI app with OAuth, Work Object events, and scoped SQL routes.

    Disables Swagger/ReDoc/OpenAPI endpoints. Exposes unauthenticated
    `GET /healthz` (`{"status": "ok"}`) and static `GET /` landing page routes,
    mounts Slack event and OAuth routes at the app root, mounts all viewer APIs
    under `/api/viewer`, and serves `/embed/viewer`, `/embed/csp-report`,
    `/reader`, and `/assets` when `frontend_dist` is set. Mounts database query
    routes only when `database_client` is set or `db_resources_file` configures
    at least one resource.

    On shutdown, the app lifespan runs `_close_hosted_resources` under
    `complete_cleanup` to close file workers (including an injected
    `supervisor_client`), the database client (including an injected
    `database_client`), and `ViewerStateStore`.

    Args:
        config: Validated single-workspace settings and host-owned secrets.
        oauth_client: Slack client override for the OAuth code exchange.
        bot_client: Slack client override for Work Object details and shared
            view replies.
        user_client_factory: Builds a per-user Slack client for file access
            checks.
        supervisor_client: Private file-worker client override (defaults to
            `SupervisorHttpClient`).
        database_client: Private database-worker client override (defaults to
            `DatabaseSupervisorClient` when database resources are configured).
        download: Bounded Slack file downloader override for tests.
        frontend_dist: Built Vite directory for `/embed/viewer`, `/reader`, and
            `/assets`; omit to run API routes without static frontend serving.

    Returns:
        Configured FastAPI app sharing one OAuth store, session signer, and
        viewer-state database.
    """
    oauth = create_bolt_user_oauth(
        client_id=config.client_id,
        client_secret=config.client_secret.get_secret_value(),
        viewer_origin=config.viewer_origin,
        database=config.oauth_database,
        slack_client=oauth_client,
    )
    sessions = ViewerSessions(config.viewer_signing_key.get_secret_value())
    db_resources = load_database_resources(
        config.workspace_root,
        config.db_resources_file,
        expected_team_id=config.team_id,
    )
    state_store = ViewerStateStore(config.state_directory)
    bot_token = config.bot_token.get_secret_value()
    handler = create_work_object_handler(
        user_token_for=oauth.user_token_for,
        auth_url_for=oauth.auth_url_for,
        bot_client=bot_client if bot_client is not None else AsyncWebClient(token=bot_token),
        sessions=sessions,
        viewer_origin=config.viewer_origin,
        db_resources=db_resources,
        user_client_factory=user_client_factory,
        state_store=state_store,
    )
    bolt_app = create_work_object_bolt_app(
        signing_secret=config.signing_secret.get_secret_value(),
        bot_token=bot_token,
        team_id=config.team_id,
        oauth=oauth,
        on_open=handler,
    )
    supervisor = (
        supervisor_client
        if supervisor_client is not None
        else SupervisorHttpClient(
            config.supervisor_url,
            api_token=config.supervisor_api_token.get_secret_value(),
            limits=config.worker_limits,
        )
    )
    preparer = SlackFilePreparer(
        config.private_file_root,
        user_token_for=oauth.user_token_for,
        user_client_factory=user_client_factory,
        download=download,
    )
    manager = HostedQueryManager(preparer, supervisor)
    db_client = database_client
    if db_client is None and db_resources.resources:
        db_client = DatabaseSupervisorClient(
            config.supervisor_url,
            api_token=config.supervisor_api_token.get_secret_value(),
            limits=config.worker_limits,
        )
    sharing = ViewSharing(
        state_store,
        SlackViewPublisher(
            bot_client if bot_client is not None else AsyncWebClient(token=bot_token, retry_handlers=[]),
            config.viewer_origin,
        ),
    )

    async def state_scope(authorization: str | None = Header(default=None)) -> ViewerScope:
        """Derive metadata ownership from the live bearer session."""
        scope = viewer_scope_from_authorization(authorization, sessions)
        user_token = await oauth.user_token_for(scope.team_id, scope.user_id)
        if user_token is None:
            raise HTTPException(status_code=401, detail="Reopen the file in Slack to authorize access.")
        try:
            await authorize_viewer_file(scope, user_client_factory(user_token))
        except SlackUserReauthorizationRequiredError as error:
            raise HTTPException(status_code=401, detail="Reopen the file in Slack to authorize access.") from error
        except SlackFileAccessDeniedError as error:
            raise HTTPException(status_code=403, detail="You cannot access this source file.") from error
        except UnsupportedSlackFileError as error:
            raise HTTPException(status_code=415, detail=str(error)) from error
        except SlackFileLookupUnavailableError as error:
            raise HTTPException(status_code=503, detail="Could not check source access. Retry shortly.") from error
        return scope

    def launch_context(request: Request) -> ViewerLaunchContext:
        return viewer_identity_from_authorization(request.headers.get("authorization"), sessions).launch

    async def database_state_scope(resource_id: str, authorization: str | None = Header(default=None)) -> ViewerScope:
        """Recheck the resource grant before every database state operation."""
        identity = database_identity_from_authorization(authorization, sessions)
        try:
            resource = db_resources.require(resource_id, identity.scope.team_id, identity.scope.user_id)
        except LookupError as error:
            raise HTTPException(status_code=404, detail="Database resource is unavailable") from error
        return ViewerScope(
            team_id=identity.scope.team_id,
            user_id=identity.scope.user_id,
            file_id=database_scope_key(resource.id, resource.kind),
        )

    def database_launch_context(request: Request) -> ViewerLaunchContext:
        # /database/launch resolves shared_view_id after checking the resource grant, so /state skips it.
        launch = database_identity_from_authorization(request.headers.get("authorization"), sessions).launch
        return launch.model_copy(update={"shared_view_id": None})

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Release private workers and HTTP connections when the API stops."""
        try:
            yield
        finally:
            await complete_cleanup(asyncio.create_task(_close_hosted_resources(manager, db_client, state_store)))

    app = FastAPI(title="Rowside", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db_resources = db_resources

    @app.middleware("http")
    async def log_viewer_http(request: Request, call_next: RequestResponseEndpoint) -> Response:
        """Record preview-stage status without logging ticket-bearing URLs."""
        response = await call_next(request)
        route = _viewer_route_category(request.url.path)
        if route is not None:
            _LOGGER.info("viewer_http route=%s method=%s status=%s", route, request.method, response.status_code)
        return response

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        """Report process liveness without exposing configuration or secrets."""
        return JSONResponse({"status": "ok"}, headers=_HEALTH_HEADERS)

    @app.get("/", response_class=HTMLResponse)
    async def landing() -> HTMLResponse:
        """Serve a static dark-mode landing page confirming routing and pointing visitors to Slack."""
        return HTMLResponse(_LANDING_HTML, headers=_LANDING_HEADERS)

    app.include_router(create_slack_events_router(bolt_app))
    app.include_router(create_slack_oauth_router(oauth))
    viewer_api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    viewer_api.add_middleware(ViewerRequestLimitsMiddleware)
    viewer_api.add_middleware(
        CORSMiddleware,
        allow_origins=["null"],
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type"],
        allow_credentials=False,
    )
    viewer_api.include_router(create_viewer_auth_router(sessions, prefix="", viewer_origin=config.viewer_origin))
    viewer_api.include_router(create_database_resource_router(sessions, db_resources, prefix="", store=state_store))
    viewer_api.include_router(
        create_state_router(
            state_store,
            database_state_scope,
            prefix="/database/{resource_id}",
            sharing=sharing,
            launch_context_for=database_launch_context,
        )
    )
    if db_client is not None:
        viewer_api.include_router(
            create_database_query_router(
                sessions,
                db_resources,
                db_client,
                limits=config.worker_limits,
                pending_export_mib=config.pending_export_mib,
            )
        )
    viewer_api.include_router(
        create_state_router(state_store, state_scope, sharing=sharing, launch_context_for=launch_context)
    )
    viewer_api.include_router(
        create_hosted_query_router(
            sessions,
            manager,
            limits=config.worker_limits,
            pending_export_mib=config.pending_export_mib,
            prefix="",
        )
    )
    app.mount("/api/viewer", viewer_api)
    if frontend_dist is not None:
        app.include_router(create_embed_router(sessions, frontend_dist, config.viewer_origin))
        app.mount("/assets", create_embed_assets_app(frontend_dist))
    return app


async def _close_hosted_resources(
    manager: HostedQueryManager, database: DatabaseWorkerClient | None, state_store: ViewerStateStore
) -> None:
    """Attempt each owned cleanup and report failures together."""
    closers = [manager.close_all]
    if database is not None:
        closers.append(database.aclose)
    closers.append(state_store.close)
    errors: list[BaseException] = []
    for close in closers:
        try:
            await close()
        except (Exception, asyncio.CancelledError, BaseExceptionGroup) as error:
            errors.append(error)
    if len(errors) == 1:
        raise errors[0]
    if errors:
        raise BaseExceptionGroup("Could not close hosted resources", errors)


def _viewer_route_category(path: str) -> str | None:
    """Collapse sensitive preview paths to fixed log labels."""
    if path == "/embed/viewer":
        return "embed"
    if path == "/api/viewer/session":
        return "session"
    if path.startswith("/api/viewer/session/") and path.endswith("/resume"):
        return "resume"
    for format in EXPORT_FILE_SPECS:
        if path == f"/api/viewer/query/export/{format}":
            return f"{format}_export"
        if path.startswith(f"/api/viewer/query/download/{format}/"):
            return f"{format}_download"
    if path.startswith("/assets/"):
        return "asset"
    return None
