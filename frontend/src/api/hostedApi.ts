import {
  INITIAL_ROW_BLOCK_SIZE,
  type ResultSchema,
  type HostedSourceInfo,
  type QueryRunResponse,
  type QueryRowBlock,
  type JsonResultPage,
  type ValueOptionsResult,
  type ViewerApi,
} from "./contracts";
import { readQueryResponse, readExportLink } from "./responses";
import { createWorkbookApi } from "./workbookApi";
import { createViewerStateApi } from "./viewerStateApi";

/** Bind all hosted viewer requests to one in-memory bearer token. */
function createHostedApi(token: string): ViewerApi {
  const authorization = { Authorization: `Bearer ${token}` };
  const jsonHeaders = { ...authorization, "Content-Type": "application/json" };
  return {
    state: createViewerStateApi("/api/viewer", authorization),
    async fetchApply(definition, signal) {
      return readQueryResponse(
        await fetch("/api/viewer/query/apply", {
          method: "POST",
          headers: jsonHeaders,
          body: JSON.stringify(definition),
          signal,
        }),
      );
    },
    workbook: createWorkbookApi("/api/viewer", authorization),
    async fetchSource(signal) {
      const response = await fetch("/api/viewer/source", { headers: authorization, signal });
      const source = await readQueryResponse<Omit<HostedSourceInfo, "kind">>(response);
      return { kind: "viewer_file", ...source };
    },
    async fetchSchema(signal, datasetId) {
      const suffix = datasetId ? `?dataset_id=${encodeURIComponent(datasetId)}` : "";
      return readQueryResponse<ResultSchema>(
        await fetch(`/api/viewer/schema${suffix}`, { headers: authorization, signal }),
      );
    },
    async fetchRun(sql, signal, datasetId, state) {
      return readQueryResponse<QueryRunResponse>(
        await fetch("/api/viewer/query/run", {
          method: "POST",
          headers: jsonHeaders,
          body: JSON.stringify({
            sql,
            start_row: 0,
            end_row: INITIAL_ROW_BLOCK_SIZE,
            sorts: state?.sorts ?? [],
            filters: state?.filters ?? {},
            ...(datasetId ? { dataset_id: datasetId } : {}),
          }),
          signal,
        }),
      );
    },
    async fetchRows(request, signal) {
      return readQueryResponse<QueryRowBlock>(
        await fetch("/api/viewer/query/rows", {
          method: "POST",
          headers: jsonHeaders,
          body: JSON.stringify(request),
          signal,
        }),
      );
    },
    async fetchJson(request, signal): Promise<JsonResultPage> {
      return readQueryResponse<JsonResultPage>(
        await fetch("/api/viewer/query/json", {
          method: "POST",
          headers: jsonHeaders,
          body: JSON.stringify(request),
          signal,
        }),
      );
    },
    async fetchExport(format, resultId, state, signal) {
      const response = await fetch(`/api/viewer/query/export/${format}`, {
        method: "POST",
        headers: jsonHeaders,
        body: JSON.stringify({ result_id: resultId, ...state }),
        signal,
      });
      return readExportLink(response);
    },
    async fetchValues(resultId, column, signal) {
      return readQueryResponse<ValueOptionsResult>(
        await fetch("/api/viewer/query/values", {
          method: "POST",
          headers: jsonHeaders,
          body: JSON.stringify({ result_id: resultId, column }),
          signal,
        }),
      );
    },
  };
}

export { createHostedApi };
