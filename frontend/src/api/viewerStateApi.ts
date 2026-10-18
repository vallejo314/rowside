import type { DeletedView, Preferences, SavedView, StoredViewerState, ViewerStateApi } from "../viewer/contracts";
import { readMetadataResponse } from "./responses";

let sessionSequence = 0;

/** Keep the demo and authenticated host on the same metadata contract. */
export function createViewerStateApi(prefix: string, authorization: Record<string, string> = {}): ViewerStateApi {
  const headers = { ...authorization, "Content-Type": "application/json" };
  return {
    sessionKey: String(++sessionSequence),
    async load(signal) {
      return readMetadataResponse<StoredViewerState>(
        await fetch(`${prefix}/state`, { headers: authorization, signal }),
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
