import type { DeletedView } from "../viewer/types";
import type {
  DatabaseStateApi,
  DatabaseStoredState,
  DatabaseSharedTarget,
  DatabaseSavedView,
  DatabaseLaunch,
} from "../database/types";
import { readMetadataResponse } from "./responses";
import { postJson } from "./jsonRequest";
import { reportDatabaseAccessError, type DatabaseAccessError } from "./databaseApi";

/** Create a saved-view client for one database resource using the given bearer token. */
function createDatabaseStateApi(
  token: string,
  resourceId: string,
  onAccessError?: DatabaseAccessError,
): DatabaseStateApi {
  const prefix = `/api/viewer/database/${encodeURIComponent(resourceId)}`;
  const authorization = { Authorization: `Bearer ${token}` };
  const post = async <T>(path: string, body: object): Promise<T> =>
    reportDatabaseAccessError(
      postJson(`${prefix}/${path}`, body, { headers: authorization }).then(readMetadataResponse<T>),
      onAccessError,
    );
  return {
    load: async (signal?: AbortSignal): Promise<DatabaseStoredState> =>
      reportDatabaseAccessError(
        fetch(`${prefix}/state`, { headers: authorization, signal }).then(readMetadataResponse<DatabaseStoredState>),
        onAccessError,
        signal,
      ),
    getShared: async (id: string, signal?: AbortSignal): Promise<DatabaseSharedTarget> =>
      reportDatabaseAccessError(
        fetch(`${prefix}/shared-views/${encodeURIComponent(id)}`, { headers: authorization, signal }).then(
          readMetadataResponse<DatabaseSharedTarget>,
        ),
        onAccessError,
        signal,
      ),
    saveView: (request) => post<DatabaseSavedView>("views", request),
    updateShared: (request) => post<DatabaseSavedView>("shared-views/update", request),
    shareView: (request) => post<DatabaseSavedView>("views/share", request),
    copyToPrivate: (request) => post<DatabaseSavedView>("shared-views/copy-private", request),
    deleteView: (request) => post<DeletedView>("views/delete", request),
    deleteShared: (request) => post<DeletedView>("shared-views/delete", request),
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

export { createDatabaseStateApi, fetchDatabaseLaunch };
