/** TanStack Query cache and mutation hook for saved views and viewer preferences. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type {
  CopyToPrivateRequest,
  DeleteViewRequest,
  Preferences,
  SavedView,
  SaveViewRequest,
  ShareViewRequest,
  StoredViewerState,
  UpdateSharedViewRequest,
  ViewerStateApi,
  ViewKind,
} from "./types";

/**
 * Load and mutate saved views and theme preferences for `api` within the active auth session.
 *
 * Uses a two-stage query (`viewer-session` keyed by `api.sessionKey`, then
 * `viewer-state` keyed by the server-confirmed `(team_id, user_id, file_id)`
 * scope) with `retry: false`. Serializes `savePreferences` per `(team_id,
 * user_id)` scope and cancels concurrent reads before each write and before
 * committing a successful result, invalidating the cache on error.
 */
function useStoredViewer(api: ViewerStateApi | undefined) {
  const client = useQueryClient();
  const session = useQuery({
    queryKey: ["viewer-session", api?.sessionKey],
    queryFn: ({ signal }) => api!.load(signal),
    enabled: Boolean(api),
    staleTime: Infinity,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const scope = session.data?.scope;
  const key = ["viewer-state", scope?.team_id, scope?.user_id, scope?.file_id];
  const records = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => api!.load(signal),
    enabled: Boolean(api && scope),
    initialData: () => session.data,
    staleTime: 30_000,
    retry: false,
    refetchOnWindowFocus: false,
  });
  // Cancel at completion too: a refetch can start while a write is pending.
  const cancelReads = () => client.cancelQueries({ queryKey: key });
  const receiveRecord = async (view: SavedView) => {
    await cancelReads();
    client.setQueryData<StoredViewerState>(key, (state) =>
      state
        ? {
            ...state,
            views: [...state.views.filter((item) => item.id !== view.id), view].sort((a, b) =>
              a.name.localeCompare(b.name),
            ),
          }
        : state,
    );
  };
  const refreshAfterError = () => {
    void client.invalidateQueries({ queryKey: key });
  };
  const saveView = useMutation({
    mutationFn: (request: SaveViewRequest) => api!.saveView(request),
    retry: false,
    onMutate: cancelReads,
    onSuccess: receiveRecord,
    onError: refreshAfterError,
  });
  const deleteView = useMutation({
    mutationFn: (request: DeleteViewRequest & { kind?: ViewKind }) =>
      request.kind === "shared"
        ? api!.deleteShared!(_requestWithoutKind(request))
        : api!.deleteView(_requestWithoutKind(request)),
    retry: false,
    onMutate: cancelReads,
    onSuccess: async ({ id }) => {
      await cancelReads();
      client.setQueryData<StoredViewerState>(key, (state) =>
        state
          ? {
              ...state,
              views: state.views.filter((view) => view.id !== id),
            }
          : state,
      );
    },
    onError: refreshAfterError,
  });
  const shareView = useMutation({
    mutationFn: (request: ShareViewRequest) => api!.shareView!(request),
    retry: false,
    onMutate: cancelReads,
    onSuccess: receiveRecord,
    onError: refreshAfterError,
  });
  const updateShared = useMutation({
    mutationFn: (request: UpdateSharedViewRequest) => api!.updateShared!(request),
    retry: false,
    onMutate: cancelReads,
    onSuccess: receiveRecord,
    onError: refreshAfterError,
  });
  const copyToPrivate = useMutation({
    mutationFn: (request: CopyToPrivateRequest) => api!.copyToPrivate!(request),
    retry: false,
    onMutate: cancelReads,
    onSuccess: receiveRecord,
    onError: refreshAfterError,
  });
  const savePreferences = useMutation({
    scope: { id: `preferences:${scope?.team_id}:${scope?.user_id}` },
    retry: false,
    onMutate: cancelReads,
    mutationFn: async (theme: Preferences["theme"]) => {
      const state = client.getQueryData<StoredViewerState>(key);
      if (!state) throw new Error("Preferences are still loading.");
      return api!.savePreferences({ theme, expected_revision: state.preferences.revision });
    },
    onSuccess: async (preferences) => {
      await cancelReads();
      client.setQueryData<StoredViewerState>(key, (state) => (state ? { ...state, preferences } : state));
    },
    onError: refreshAfterError,
  });
  return {
    data: records.data,
    error: session.error ?? records.error,
    retry: () => (scope ? records.refetch() : session.refetch()),
    saveView,
    deleteView,
    savePreferences,
    shareView,
    updateShared,
    copyToPrivate,
    canShare: Boolean(api?.shareView && records.data?.launch?.thread),
    supportsSharing: Boolean(api?.shareView),
    canCopy: Boolean(api?.copyToPrivate),
    getShared: api?.getShared,
  };
}

function _requestWithoutKind(request: DeleteViewRequest): DeleteViewRequest {
  return { view_id: request.view_id, expected_revision: request.expected_revision };
}

export { useStoredViewer };
