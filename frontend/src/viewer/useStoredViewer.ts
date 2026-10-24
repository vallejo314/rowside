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
} from "./contracts";

/** Cache private and shared records within the current authentication session. */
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
    onSuccess: async (view) => {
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
    },
    onError: () => {
      void client.invalidateQueries({ queryKey: key });
    },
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
    onError: () => {
      void client.invalidateQueries({ queryKey: key });
    },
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
      return api!.savePreferences(theme, state.preferences.revision);
    },
    onSuccess: async (preferences) => {
      await cancelReads();
      client.setQueryData<StoredViewerState>(key, (state) => (state ? { ...state, preferences } : state));
    },
    onError: () => {
      void client.invalidateQueries({ queryKey: key });
    },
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
