"""FastAPI router (`create_database_resource_router`) and response model (`DatabaseLaunch`) for database discovery.

Lists the database resources granted to a signed viewer session and resolves
shared database Work Object cards after rechecking current resource grants.
"""

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel

from rowside.auth.api import database_identity_from_authorization
from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.db_resource import DatabaseResourceInfo, DatabaseResourceRegistry, database_scope_key
from rowside.domain.saved_view import DatabaseSavedSource
from rowside.domain.viewer_launch import SharedViewTarget, ViewerLaunchContext
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.store import StateDataError, StateNotFoundError, StateStoreClosedError, ViewerStateStore


class DatabaseLaunch(BaseModel):
    """Locate an authorized shared view for a database-reader launch."""

    resource_id: str | None = None
    launch: ViewerLaunchContext
    initial_view: SharedViewTarget | None = None


def create_database_resource_router(
    sessions: ViewerSessions,
    registry: DatabaseResourceRegistry,
    *,
    prefix: str = "/api/viewer",
    store: ViewerStateStore | None = None,
) -> APIRouter:
    """Build `/database/resources` and `/database/launch` routes for database sessions.

    Sets `Cache-Control: no-store` on successful responses. `/database/resources`
    returns granted resource metadata (`id`, `label`, `kind`) from `registry`
    without opening a database connection.

    `/database/launch` returns `DatabaseLaunch(launch=...)` with no
    `initial_view` when `shared_view_id` or `store` is absent. Otherwise it
    looks up `shared_view_id` in `store` and requires a `DatabaseSavedSource`
    whose `resource_id` and `engine` still match a granted resource in
    `registry` (returning HTTP 404 on missing/denied views, 500 on corrupt
    stored data, or 503 if `store` is closed).
    """
    router = APIRouter(prefix=prefix, tags=["database-resources"])

    @router.get("/database/resources")
    async def resources(
        response: Response, authorization: str | None = Header(default=None)
    ) -> tuple[DatabaseResourceInfo, ...]:
        """Recheck the configured grants without opening a DB connection."""
        identity = database_identity_from_authorization(authorization, sessions)
        response.headers["Cache-Control"] = "no-store"
        return registry.allowed(identity.scope.team_id, identity.scope.user_id)

    @router.get("/database/launch")
    async def launch(response: Response, authorization: str | None = Header(default=None)) -> DatabaseLaunch:
        """Resolve a shared Item only after checking its current resource grant."""
        identity = database_identity_from_authorization(authorization, sessions)
        response.headers["Cache-Control"] = "no-store"
        context = identity.launch
        if context.shared_view_id is None or store is None:
            return DatabaseLaunch(launch=context)
        try:
            source = await store.locate_shared_source(identity.scope.team_id, context.shared_view_id)
            if not isinstance(source, DatabaseSavedSource):
                raise StateNotFoundError("Shared database view not found")
            resource = registry.require(source.resource_id, identity.scope.team_id, identity.scope.user_id)
            if resource.kind != source.engine:
                raise LookupError("Database resource is unavailable")
            scope = ViewerScope(
                team_id=identity.scope.team_id,
                user_id=identity.scope.user_id,
                file_id=database_scope_key(resource.id, resource.kind),
            )
            target = await store.get_shared(scope, context.shared_view_id)
        except (LookupError, StateNotFoundError) as error:
            raise HTTPException(status_code=404, detail="Shared database view is unavailable") from error
        except StateDataError as error:
            raise HTTPException(status_code=500, detail="Shared database view is unavailable") from error
        except StateStoreClosedError as error:
            raise HTTPException(status_code=503, detail="Shared database view is unavailable") from error
        return DatabaseLaunch(resource_id=source.resource_id, launch=context, initial_view=target)

    return router
