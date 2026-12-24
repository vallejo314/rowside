/**
 * Unauthenticated local demo routes implementing `ViewerApi` over `/api/example/*`.
 */

import {
  type DemoSourceInfo,
  type ResultSchema,
  type FileSchemaRequest,
  type ValueOptionsResult,
  type ValueOptionsRequest,
  type QueryRunResponse,
  type FileQueryRunRequest,
  type QueryRowsRequest,
  type QueryRowBlock,
  type JsonResultPage,
  type ExportRequest,
  type ExportLink,
  type ViewerApi,
} from "./types";
import { readMetadataResponse, readQueryResponse, readExportLink } from "./responses";
import { createWorkbookApi } from "./workbookApi";
import { createViewerStateApi } from "./viewerStateApi";
import { postJson } from "./jsonRequest";
import { queryRunBody } from "./queryRun";

/** Identify the fixed source file selected by the demo API. */
async function fetchDemoSource(signal?: AbortSignal): Promise<DemoSourceInfo> {
  return readMetadataResponse<DemoSourceInfo>(await fetch("/api/example/source", { signal }));
}

/** Read source columns for SQL completion, allowing stale requests to be canceled. */
async function fetchDemoSchema({ datasetId }: FileSchemaRequest, signal?: AbortSignal): Promise<ResultSchema> {
  const suffix = datasetId ? `?dataset_id=${encodeURIComponent(datasetId)}` : "";
  return readMetadataResponse<ResultSchema>(await fetch(`/api/example/schema${suffix}`, { signal }));
}

/** Load distinct choices from a string column in the current SQL result. */
async function fetchQueryValues(
  { resultId, column }: ValueOptionsRequest,
  signal?: AbortSignal,
): Promise<ValueOptionsResult> {
  return readMetadataResponse<ValueOptionsResult>(
    await postJson("/api/example/query/values", { result_id: resultId, column }, { signal }),
  );
}

/** Store one SQL result and return its first grid block. */
async function fetchQueryRun(request: FileQueryRunRequest, signal?: AbortSignal): Promise<QueryRunResponse> {
  const response = await postJson("/api/example/query/run", queryRunBody(request), { signal });
  return readQueryResponse<QueryRunResponse>(response);
}

/** Request one SQL result page from the local demo worker. */
async function fetchQueryRows(request: QueryRowsRequest, signal?: AbortSignal): Promise<QueryRowBlock> {
  const response = await postJson("/api/example/query/rows", request, { signal });
  return readQueryResponse<QueryRowBlock>(response);
}

/** Fetch one formatted page from the local demo's stored SQL result. */
async function fetchDemoJsonPage(request: QueryRowsRequest, signal?: AbortSignal): Promise<JsonResultPage> {
  return readQueryResponse<JsonResultPage>(await postJson("/api/example/query/json", request, { signal }));
}

/** Prepare a one-time demo download with the grid's current order and filters. */
async function fetchDemoExport({ format, resultId, state }: ExportRequest, signal?: AbortSignal): Promise<ExportLink> {
  const response = await postJson(`/api/example/query/export/${format}`, { result_id: resultId, ...state }, { signal });
  return readExportLink(response);
}

/**
 * Local demo `ViewerApi` instance pinned to `/api/example`.
 *
 * Captures any `shared_view` query parameter from `window.location.search` at
 * module initialization for `state.load()`.
 */
const demoApi: ViewerApi = {
  state: createViewerStateApi(
    "/api/example",
    {},
    typeof window === "undefined" ? null : new URLSearchParams(window.location.search).get("shared_view"),
  ),
  workbook: createWorkbookApi("/api/example"),
  fetchSource: fetchDemoSource,
  fetchSchema: fetchDemoSchema,
  fetchRun: fetchQueryRun,
  fetchRows: fetchQueryRows,
  fetchJson: fetchDemoJsonPage,
  fetchExport: fetchDemoExport,
  fetchValues: fetchQueryValues,
  async fetchApply(definition, signal) {
    return readQueryResponse(await postJson("/api/example/query/apply", definition, { signal }));
  },
};

export {
  fetchDemoSource,
  fetchDemoSchema,
  fetchQueryValues,
  fetchQueryRun,
  fetchQueryRows,
  fetchDemoJsonPage,
  fetchDemoExport,
  demoApi,
};
