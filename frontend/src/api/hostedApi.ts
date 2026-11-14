import {
  INITIAL_ROW_BLOCK_SIZE,
  type ResultSchema,
  type HostedSourceInfo,
  type QueryRunResponse,
  type QueryRowBlock,
  type JsonResultPage,
  type ValueOptionsResult,
  type ViewerApi,
} from "./types";
import { readQueryResponse, readExportLink } from "./responses";
import { createWorkbookApi } from "./workbookApi";
import { createViewerStateApi } from "./viewerStateApi";
import { postJson } from "./jsonRequest";

/** Bind all hosted viewer requests to one in-memory bearer token. */
function createHostedApi(token: string): ViewerApi {
  const authorization = { Authorization: `Bearer ${token}` };
  return {
    state: createViewerStateApi("/api/viewer", authorization),
    async fetchApply(definition, signal) {
      return readQueryResponse(
        await postJson("/api/viewer/query/apply", definition, { headers: authorization, signal }),
      );
    },
    workbook: createWorkbookApi("/api/viewer", authorization),
    async fetchSource(signal) {
      const response = await fetch("/api/viewer/source", { headers: authorization, signal });
      const source = await readQueryResponse<Omit<HostedSourceInfo, "kind">>(response);
      return { kind: "viewer_file", ...source };
    },
    async fetchSchema({ datasetId }, signal) {
      const suffix = datasetId ? `?dataset_id=${encodeURIComponent(datasetId)}` : "";
      return readQueryResponse<ResultSchema>(
        await fetch(`/api/viewer/schema${suffix}`, { headers: authorization, signal }),
      );
    },
    async fetchRun({ sql, datasetId, state }, signal) {
      return readQueryResponse<QueryRunResponse>(
        await postJson(
          "/api/viewer/query/run",
          {
            sql,
            start_row: 0,
            end_row: INITIAL_ROW_BLOCK_SIZE,
            sorts: state?.sorts ?? [],
            filters: state?.filters ?? {},
            ...(datasetId ? { dataset_id: datasetId } : {}),
          },
          { headers: authorization, signal },
        ),
      );
    },
    async fetchRows(request, signal) {
      return readQueryResponse<QueryRowBlock>(
        await postJson("/api/viewer/query/rows", request, { headers: authorization, signal }),
      );
    },
    async fetchJson(request, signal): Promise<JsonResultPage> {
      return readQueryResponse<JsonResultPage>(
        await postJson("/api/viewer/query/json", request, { headers: authorization, signal }),
      );
    },
    async fetchExport({ format, resultId, state }, signal) {
      const response = await postJson(
        `/api/viewer/query/export/${format}`,
        { result_id: resultId, ...state },
        { headers: authorization, signal },
      );
      return readExportLink(response);
    },
    async fetchValues({ resultId, column }, signal) {
      return readQueryResponse<ValueOptionsResult>(
        await postJson("/api/viewer/query/values", { result_id: resultId, column }, { headers: authorization, signal }),
      );
    },
  };
}

export { createHostedApi };
