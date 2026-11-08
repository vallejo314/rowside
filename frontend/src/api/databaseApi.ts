import {
  INITIAL_ROW_BLOCK_SIZE,
  type ExportFormat,
  type ExportLink,
  type JsonResultPage,
  type QueryRowBlock,
  type QueryRowsRequest,
  type QueryRunResponse,
  type ResultViewState,
  type ValueOptionsResult,
} from "./contracts";
import { readMetadataResponse, readQueryResponse } from "./responses";

type DatabaseResource = { id: string; label: string; kind: "postgres" | "starrocks" };
type DatabaseColumn = {
  schema_name: string;
  table_name: string;
  column_name: string;
  data_type: string;
  relation_kind: "table" | "view";
};
type DatabaseCatalog = { database_name?: string; columns: DatabaseColumn[] };

function createDatabaseApi(token: string, resourceId: string) {
  const authorization = { Authorization: `Bearer ${token}` };
  const jsonHeaders = { ...authorization, "Content-Type": "application/json" };
  const post = async <T>(path: string, body: object, signal?: AbortSignal): Promise<T> =>
    readQueryResponse<T>(
      await fetch(`/api/viewer/database/query/${path}`, {
        method: "POST",
        headers: jsonHeaders,
        body: JSON.stringify({ resource_id: resourceId, ...body }),
        signal,
      }),
    );
  return {
    fetchCatalog: async (signal?: AbortSignal): Promise<DatabaseCatalog> =>
      readMetadataResponse(
        await fetch(`/api/viewer/database/${encodeURIComponent(resourceId)}/catalog`, {
          headers: authorization,
          signal,
        }),
      ),
    fetchRun: (sql: string, signal?: AbortSignal, state?: ResultViewState): Promise<QueryRunResponse> =>
      post(
        "run",
        {
          sql,
          start_row: 0,
          end_row: INITIAL_ROW_BLOCK_SIZE,
          sorts: state?.sorts ?? [],
          filters: state?.filters ?? {},
        },
        signal,
      ),
    fetchRows: (request: QueryRowsRequest, signal?: AbortSignal): Promise<QueryRowBlock> =>
      post("rows", request, signal),
    fetchJson: (request: QueryRowsRequest, signal?: AbortSignal): Promise<JsonResultPage> =>
      post("json", request, signal),
    fetchValues: (resultId: string, column: string, signal?: AbortSignal): Promise<ValueOptionsResult> =>
      post("values", { result_id: resultId, column }, signal),
    fetchExport: (
      format: ExportFormat,
      resultId: string,
      state: ResultViewState,
      signal?: AbortSignal,
    ): Promise<ExportLink> => post(`export/${format}`, { result_id: resultId, ...state }, signal),
  };
}

async function fetchDatabaseResources(token: string, signal?: AbortSignal): Promise<DatabaseResource[]> {
  return readMetadataResponse(
    await fetch("/api/viewer/database/resources", {
      headers: { Authorization: `Bearer ${token}` },
      signal,
    }),
  );
}

export { type DatabaseResource, type DatabaseColumn, type DatabaseCatalog, createDatabaseApi, fetchDatabaseResources };
