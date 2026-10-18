import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { DeleteViewRequest, Preferences, SaveViewRequest, StoredViewerState, ViewerStateApi } from "./contracts";

/** Cache private records within the current authentication session and identity. */
export function useStoredViewer(api: ViewerStateApi | undefined) {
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
    mutationFn: (request: DeleteViewRequest) => api!.deleteView(request),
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
  };
}
