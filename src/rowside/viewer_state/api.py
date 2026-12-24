"""FastAPI router factory (`create_state_router`) for viewer state and saved views.

Mounted by both the local demo and the hosted Slack file/database APIs. Each
route derives the caller's `ViewerScope` from the injected `scope_for_request`
dependency rather than client-supplied IDs, sets `Cache-Control: no-store` on
successful responses, and maps store/publication errors to HTTP 404, 409, 410,
422, 500, 502, and 503.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response

from rowside.domain.saved_view import (
    VIEW_ID_PATTERN,
    CopyToPrivateRequest,
    DeletedView,
    DeleteViewRequest,
    Preferences,
    PreferenceUpdate,
    SavedView,
    SaveViewRequest,
    ShareViewRequest,
    UpdateSharedViewRequest,
)
from rowside.domain.viewer_launch import SharedViewTarget, ViewerLaunchContext, ViewerSessionState
from rowside.domain.viewer_scope import ViewerScope
from rowside.viewer_state.publishing import PublicationError, ViewSharing
from rowside.viewer_state.store import (
    StateCapacityError,
    StateConflictError,
    StateDataError,
    StateDeletedError,
    StateNotFoundError,
    StateStoreClosedError,
    ViewerStateStore,
)


def create_state_router(
    store: ViewerStateStore,
    scope_for_request: Callable[..., ViewerScope] | Callable[..., Awaitable[ViewerScope]],
    *,
    prefix: str = "",
    sharing: ViewSharing | None = None,
    launch_context_for: Callable[[Request], ViewerLaunchContext] | None = None,
) -> APIRouter:
    """Build a FastAPI router for saved views and user preferences.

    Every route gets its `ViewerScope` from the `scope_for_request` dependency
    (authenticated scope or fixed local demo scope). `POST /views/share`
    requires both `sharing` and a `launch_context_for` callback returning a
    verified `thread`, returning HTTP 409 otherwise. When `sharing` is omitted,
    `POST /shared-views/update` writes to `store` without refreshing a Slack
    reply.
    """
    router = APIRouter(prefix=prefix, tags=["viewer-state"])

    @router.get("/state")
    async def load_state(
        scope: Annotated[ViewerScope, Depends(scope_for_request)], response: Response, request: Request
    ) -> ViewerSessionState:
        """Read only the current user's preferences and current-file views."""
        response.headers["Cache-Control"] = "no-store"
        records = await _store_result(store.load(scope))
        launch = launch_context_for(request) if launch_context_for else ViewerLaunchContext()
        initial = None
        if launch.shared_view_id:
            initial = await _state_result(store.get_shared(scope, launch.shared_view_id))
        return ViewerSessionState(**records.model_dump(), launch=launch, initial_view=initial)

    @router.get("/shared-views/{view_id}")
    async def get_shared_view(
        view_id: Annotated[str, Path(pattern=VIEW_ID_PATTERN)],
        scope: Annotated[ViewerScope, Depends(scope_for_request)],
        response: Response,
    ) -> SharedViewTarget:
        """Read a shared definition or its deleted-source fallback."""
        response.headers["Cache-Control"] = "no-store"
        return await _state_result(store.get_shared(scope, view_id))

    @router.post("/views/share")
    async def share_view(
        payload: ShareViewRequest,
        request: Request,
        scope: Annotated[ViewerScope, Depends(scope_for_request)],
        response: Response,
    ) -> SavedView:
        """Copy and publish a private revision to the launch's verified thread."""
        response.headers["Cache-Control"] = "no-store"
        context = launch_context_for(request) if launch_context_for else ViewerLaunchContext()
        if sharing is None or context.thread is None:
            raise HTTPException(
                status_code=409, detail="Open the viewer from a Slack message to share into its thread."
            )
        return await _state_result(sharing.share(scope, payload, context.thread))

    @router.post("/shared-views/update")
    async def update_shared_view(
        payload: UpdateSharedViewRequest,
        scope: Annotated[ViewerScope, Depends(scope_for_request)],
        response: Response,
    ) -> SavedView:
        """Save the selected shared revision for every authorized file viewer."""
        response.headers["Cache-Control"] = "no-store"
        return await _state_result(sharing.update(scope, payload) if sharing else store.update_shared(scope, payload))

    @router.post("/shared-views/delete")
    async def delete_shared_view(
        payload: DeleteViewRequest,
        scope: Annotated[ViewerScope, Depends(scope_for_request)],
        response: Response,
    ) -> DeletedView:
        """Remove a shared definition while leaving existing viewers alone."""
        response.headers["Cache-Control"] = "no-store"
        return DeletedView(id=await _state_result(store.delete_shared(scope, payload)))

    @router.post("/shared-views/copy-private")
    async def copy_shared_to_private(
        payload: CopyToPrivateRequest,
        scope: Annotated[ViewerScope, Depends(scope_for_request)],
        response: Response,
    ) -> SavedView:
        """Copy a shared revision over the caller's matching private name."""
        response.headers["Cache-Control"] = "no-store"
        return await _state_result(store.copy_to_private(scope, payload))

    @router.post("/views")
    async def save_view(
        request: SaveViewRequest, scope: Annotated[ViewerScope, Depends(scope_for_request)], response: Response
    ) -> SavedView:
        """Save a private definition without granting anyone source access."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return await _store_result(store.save_view(scope, request))
        except StateNotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (StateConflictError, StateCapacityError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.post("/views/delete")
    async def delete_view(
        request: DeleteViewRequest, scope: Annotated[ViewerScope, Depends(scope_for_request)], response: Response
    ) -> DeletedView:
        """Delete the current user's matching saved-view revision."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return DeletedView(id=await _store_result(store.delete_view(scope, request)))
        except StateNotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except StateConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @router.post("/preferences")
    async def save_preferences(
        request: PreferenceUpdate, scope: Annotated[ViewerScope, Depends(scope_for_request)], response: Response
    ) -> Preferences:
        """Apply a preference update only to the session's user and workspace."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return await _store_result(store.save_preferences(scope, request))
        except StateConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    return router


async def _state_result[Result](operation: Awaitable[Result]) -> Result:
    try:
        return await _store_result(operation)
    except StateDeletedError as error:
        raise HTTPException(status_code=410, detail=str(error)) from error
    except StateNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (StateConflictError, StateCapacityError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except PublicationError as error:
        raise HTTPException(status_code=503 if error.uncertain else 502, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


async def _store_result[Result](operation: Awaitable[Result]) -> Result:
    """Report store failures without returning invalid persisted data."""
    try:
        return await operation
    except StateDataError as error:
        raise HTTPException(status_code=500, detail="Saved view data could not be loaded") from error
    except StateStoreClosedError as error:
        raise HTTPException(status_code=503, detail="Viewer state is unavailable") from error
