/**
 * Authenticated HTTP client for database catalogs, SQL queries, and exports.
 *
 * Binds database endpoints to an in-memory bearer token and routes expired
 * snapshots (`410`) and revoked grants (`401`/`404`) through callbacks.
 */

import {
  type ExportRequest,
  type ExportLink,
  type JsonResultPage,
  type QueryRowBlock,
  type QueryRowsRequest,
  type QueryRunResponse,
  type QueryRunRequest,
  type ValueOptionsResult,
  type ValueOptionsRequest,
} from "./types";
import { ApiRequestError, readMetadataResponse, readQueryResponse } from "./responses";
import { postJson } from "./jsonRequest";
import { queryRunBody } from "./queryRun";
import type { DatabaseResource, DatabaseCatalog, DatabaseQueryApi } from "../database/types";

type DatabaseAccessError = (status: 401 | 404) => void;

/**
 * Create a query client for one database resource using an in-memory bearer token.
 *
 * Calls `onResultExpired(resultId)` when a result-bound query POST returns HTTP
 * `410` while not aborted, and forwards `401` or resource-unavailable `404`
 * failures to `onAccessError` before rejecting.
 */
function createDatabaseApi(
  token: string,
  resourceId: string,
  onAccessError?: DatabaseAccessError,
  onResultExpired?: (resultId: string) => void,
): DatabaseQueryApi {
  const authorization = { Authorization: `Bearer ${token}` };
  const post = async <T>(path: string, body: object, signal?: AbortSignal): Promise<T> =>
    reportDatabaseAccessError(
      postJson(
        `/api/viewer/database/query/${path}`,
        { resource_id: resourceId, ...body },
        { headers: authorization, signal },
      ).then((response) => {
        if (response.status === 410 && !signal?.aborted && "result_id" in body && typeof body.result_id === "string")
          onResultExpired?.(body.result_id);
        return readQueryResponse<T>(response);
      }),
      onAccessError,
      signal,
    );
  return {
    fetchCatalog: async (signal?: AbortSignal): Promise<DatabaseCatalog> =>
      reportDatabaseAccessError(
        fetch(`/api/viewer/database/${encodeURIComponent(resourceId)}/catalog`, {
          headers: authorization,
          signal,
        }).then(readMetadataResponse<DatabaseCatalog>),
        onAccessError,
        signal,
      ),
    fetchRun: ({ sql, state, startRow }: QueryRunRequest, signal?: AbortSignal): Promise<QueryRunResponse> =>
      post("run", queryRunBody({ sql, state, startRow }), signal),
    fetchRows: (request: QueryRowsRequest, signal?: AbortSignal): Promise<QueryRowBlock> =>
      post("rows", request, signal),
    fetchJson: (request: QueryRowsRequest, signal?: AbortSignal): Promise<JsonResultPage> =>
      post("json", request, signal),
    fetchValues: ({ resultId, column }: ValueOptionsRequest, signal?: AbortSignal): Promise<ValueOptionsResult> =>
      post("values", { result_id: resultId, column }, signal),
    fetchExport: ({ format, resultId, state }: ExportRequest, signal?: AbortSignal): Promise<ExportLink> =>
      post(`export/${format}`, { result_id: resultId, ...state }, signal),
  };
}

/** Fetch the database resources granted to the authenticated Slack user. */
async function fetchDatabaseResources(token: string, signal?: AbortSignal): Promise<DatabaseResource[]> {
  return readMetadataResponse(
    await fetch("/api/viewer/database/resources", {
      headers: { Authorization: `Bearer ${token}` },
      signal,
    }),
  );
}

/**
 * Forward `401` or resource-unavailable `404` `ApiRequestError`s to `onAccessError` when not aborted, then rethrow.
 *
 * Only `404` errors whose message is `"Database resource is unavailable"` trigger
 * `onAccessError`; other `404` responses pass through untouched.
 */
async function reportDatabaseAccessError<T>(
  request: Promise<T>,
  onAccessError?: DatabaseAccessError,
  signal?: AbortSignal,
): Promise<T> {
  try {
    return await request;
  } catch (error) {
    if (
      !signal?.aborted &&
      error instanceof ApiRequestError &&
      (error.status === 401 || (error.status === 404 && error.message === "Database resource is unavailable"))
    )
      onAccessError?.(error.status);
    throw error;
  }
}

export { createDatabaseApi, fetchDatabaseResources, reportDatabaseAccessError, type DatabaseAccessError };
