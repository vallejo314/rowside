import type {
  DeletedView,
  Preferences,
  SavedView,
  SharedViewTarget,
  StoredViewerState,
  ViewerStateApi,
} from "../viewer/contracts";
import { readMetadataResponse } from "./responses";

let sessionSequence = 0;

/** Keep the demo and authenticated host on the same metadata contract. */
function createViewerStateApi(
  prefix: string,
  authorization: Record<string, string> = {},
  initialSharedView: string | null = null,
): ViewerStateApi {
  const headers = { ...authorization, "Content-Type": "application/json" };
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
    async saveView(request) {
      return readMetadataResponse<SavedView>(
        await fetch(`${prefix}/views`, { method: "POST", headers, body: JSON.stringify(request) }),
      );
    },
    async deleteView(request) {
      return readMetadataResponse<DeletedView>(
        await fetch(`${prefix}/views/delete`, { method: "POST", headers, body: JSON.stringify(request) }),
      );
    },
    async getShared(id, signal) {
      return readMetadataResponse<SharedViewTarget>(
        await fetch(`${prefix}/shared-views/${encodeURIComponent(id)}`, { headers: authorization, signal }),
      );
    },
    async shareView(request) {
      return readMetadataResponse<SavedView>(
        await fetch(`${prefix}/views/share`, { method: "POST", headers, body: JSON.stringify(request) }),
      );
    },
    async updateShared(request) {
      return readMetadataResponse<SavedView>(
        await fetch(`${prefix}/shared-views/update`, { method: "POST", headers, body: JSON.stringify(request) }),
      );
    },
    async deleteShared(request) {
      return readMetadataResponse<DeletedView>(
        await fetch(`${prefix}/shared-views/delete`, { method: "POST", headers, body: JSON.stringify(request) }),
      );
    },
    async copyToPrivate(request) {
      return readMetadataResponse<SavedView>(
        await fetch(`${prefix}/shared-views/copy-private`, { method: "POST", headers, body: JSON.stringify(request) }),
      );
    },
    async savePreferences(theme, expectedRevision) {
      return readMetadataResponse<Preferences>(
        await fetch(`${prefix}/preferences`, {
          method: "POST",
          headers,
          body: JSON.stringify({ theme, expected_revision: expectedRevision }),
        }),
      );
    },
  };
}

export { createViewerStateApi };
