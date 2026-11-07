import type { ColumnLayout } from "../viewer/contracts";
import type { ResultViewState } from "./contracts";
import type { DatabaseResource } from "./databaseApi";
import { readMetadataResponse } from "./responses";

type DatabaseSavedViewDefinition = (
  | {
      version: 2;
      source: { kind: "database"; resource_id: string; engine?: "postgres" };
    }
  | {
      version: 3;
      source: { kind: "database"; resource_id: string; engine: DatabaseResource["kind"] };
    }
) & {
  sql: string;
  grid: ResultViewState;
  columns: ColumnLayout[];
  result_view: "table" | "json";
};
type DatabaseSavedView = {
  kind: "private" | "shared";
  id: string;
  name: string;
  revision: number;
  definition: DatabaseSavedViewDefinition;
  reply_warning?: string | null;
};
type DatabaseSharedTarget = {
  source: DatabaseSavedViewDefinition["source"];
  view: DatabaseSavedView | null;
};
type DatabaseLaunch = {
  resource_id: string | null;
  launch: { thread: { channel_id: string; thread_ts: string } | null; shared_view_id: string | null };
  initial_view: DatabaseSharedTarget | null;
};
type DatabaseStoredState = { views: DatabaseSavedView[]; initial_view: DatabaseSharedTarget | null };

function createDatabaseStateApi(token: string, resourceId: string) {
  const prefix = `/api/viewer/database/${encodeURIComponent(resourceId)}`;
  const authorization = { Authorization: `Bearer ${token}` };
  const headers = { ...authorization, "Content-Type": "application/json" };
  const post = async <T>(path: string, body: object): Promise<T> =>
    readMetadataResponse<T>(await fetch(`${prefix}/${path}`, { method: "POST", headers, body: JSON.stringify(body) }));
  return {
    load: async (signal?: AbortSignal): Promise<DatabaseStoredState> =>
      readMetadataResponse(await fetch(`${prefix}/state`, { headers: authorization, signal })),
    getShared: async (id: string, signal?: AbortSignal): Promise<DatabaseSharedTarget> =>
      readMetadataResponse(
        await fetch(`${prefix}/shared-views/${encodeURIComponent(id)}`, { headers: authorization, signal }),
      ),
    save: (
      name: string,
      definition: DatabaseSavedViewDefinition,
      active?: DatabaseSavedView,
    ): Promise<DatabaseSavedView> =>
      post("views", {
        name,
        definition,
        ...(active ? { view_id: active.id, expected_revision: active.revision } : {}),
      }),
    updateShared: (
      name: string,
      definition: DatabaseSavedViewDefinition,
      active: DatabaseSavedView,
    ): Promise<DatabaseSavedView> =>
      post("shared-views/update", { name, definition, view_id: active.id, expected_revision: active.revision }),
    share: (name: string, active: DatabaseSavedView, operationId: string): Promise<DatabaseSavedView> =>
      post("views/share", {
        name,
        private_view_id: active.id,
        expected_revision: active.revision,
        operation_id: operationId,
      }),
    copy: (active: DatabaseSavedView): Promise<DatabaseSavedView> =>
      post("shared-views/copy-private", { shared_view_id: active.id, expected_revision: active.revision }),
    delete: (active: DatabaseSavedView): Promise<void> =>
      post(active.kind === "shared" ? "shared-views/delete" : "views/delete", {
        view_id: active.id,
        expected_revision: active.revision,
      }),
  };
}

async function fetchDatabaseLaunch(token: string, signal?: AbortSignal): Promise<DatabaseLaunch> {
  return readMetadataResponse(
    await fetch("/api/viewer/database/launch", {
      headers: { Authorization: `Bearer ${token}` },
      signal,
    }),
  );
}

export {
  type DatabaseSavedViewDefinition,
  type DatabaseSavedView,
  type DatabaseSharedTarget,
  type DatabaseLaunch,
  type DatabaseStoredState,
  createDatabaseStateApi,
  fetchDatabaseLaunch,
};
