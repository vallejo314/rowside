"""List configured database resources for a signed Slack reader launch."""

from fastapi import APIRouter, Header, Response

from rowside.auth.api import database_identity_from_authorization
from rowside.auth.viewer_sessions import ViewerSessions
from rowside.domain.db_resource import DatabaseResourceInfo, DatabaseResourceRegistry


def create_database_resource_router(
    sessions: ViewerSessions, registry: DatabaseResourceRegistry, *, prefix: str = "/api/viewer"
) -> APIRouter:
    """Expose only the IDs and names granted to this database-reader session."""
    router = APIRouter(prefix=prefix, tags=["database-resources"])

    @router.get("/database/resources")
    async def resources(
        response: Response, authorization: str | None = Header(default=None)
    ) -> tuple[DatabaseResourceInfo, ...]:
        """Recheck the configured grants without opening a DB connection."""
        identity = database_identity_from_authorization(authorization, sessions)
        response.headers["Cache-Control"] = "no-store"
        return registry.allowed(identity.scope.team_id, identity.scope.user_id)

    return router
