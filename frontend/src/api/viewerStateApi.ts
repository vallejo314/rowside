import type {
  DeletedView,
  Preferences,
  SavedView,
  SharedViewTarget,
  StoredViewerState,
  ViewerStateApi,
} from "../viewer/contracts";
import { readMetadataResponse } from "./responses";
import { postJson } from "./jsonRequest";

let sessionSequence = 0;

/** Keep the demo and authenticated host on the same metadata contract. */
function createViewerStateApi(
  prefix: string,
  authorization: Record<string, string> = {},
  initialSharedView: string | null = null,
): ViewerStateApi {
  const headers = { ...authorization };
  const post = async <T>(path: string, request: unknown): Promise<T> =>
    readMetadataResponse<T>(await postJson(`${prefix}/${path}`, request, { headers }));
  return {
    sessionKey: String(++sessionSequence),
    async load(signal) {
      return readMetadataResponse<StoredViewerState>(
        await fetch(
          `${prefix}/state${initialSharedView ? `?shared_view=${encodeURIComponent(initialSharedView)}` : ""}`,
          { headers: authorization, signal },
        ),
      );
    },
    saveView: (request) => post<SavedView>("views", request),
    deleteView: (request) => post<DeletedView>("views/delete", request),
    async getShared(id, signal) {
      return readMetadataResponse<SharedViewTarget>(
        await fetch(`${prefix}/shared-views/${encodeURIComponent(id)}`, { headers: authorization, signal }),
      );
    },
    shareView: (request) => post<SavedView>("views/share", request),
    updateShared: (request) => post<SavedView>("shared-views/update", request),
    deleteShared: (request) => post<DeletedView>("shared-views/delete", request),
    copyToPrivate: (request) => post<SavedView>("shared-views/copy-private", request),
    savePreferences: (theme, expectedRevision) =>
      post<Preferences>("preferences", { theme, expected_revision: expectedRevision }),
  };
}

export { createViewerStateApi };
