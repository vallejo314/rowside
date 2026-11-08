import {
  INITIAL_ROW_BLOCK_SIZE,
  type DemoSourceInfo,
  type ResultSchema,
  type ValueOptionsResult,
  type QueryRunResponse,
  type QueryRowsRequest,
  type QueryRowBlock,
  type JsonResultPage,
  type ExportFormat,
  type ResultViewState,
  type ExportLink,
  type ViewerApi,
} from "./contracts";
import { readMetadataResponse, readQueryResponse, readExportLink } from "./responses";
import { createWorkbookApi } from "./workbookApi";
import { createViewerStateApi } from "./viewerStateApi";

/** Identify the fixed source file selected by the demo API. */
async function fetchDemoSource(signal?: AbortSignal): Promise<DemoSourceInfo> {
  return readMetadataResponse<DemoSourceInfo>(await fetch("/api/example/source", { signal }));
}

/** Read source columns for SQL completion, allowing stale requests to be canceled. */
async function fetchDemoSchema(signal?: AbortSignal, datasetId?: string): Promise<ResultSchema> {
  const suffix = datasetId ? `?dataset_id=${encodeURIComponent(datasetId)}` : "";
  return readMetadataResponse<ResultSchema>(await fetch(`/api/example/schema${suffix}`, { signal }));
}

/** Load distinct choices from a string column in the current SQL result. */
async function fetchQueryValues(resultId: string, column: string, signal?: AbortSignal): Promise<ValueOptionsResult> {
  return readMetadataResponse<ValueOptionsResult>(
    await fetch("/api/example/query/values", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ result_id: resultId, column }),
      signal,
    }),
  );
}

/** Store one SQL result and return its first grid block. */
async function fetchQueryRun(
  sql: string,
  signal?: AbortSignal,
  datasetId?: string,
  state?: ResultViewState,
): Promise<QueryRunResponse> {
  const response = await fetch("/api/example/query/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      sql,
      start_row: 0,
      end_row: INITIAL_ROW_BLOCK_SIZE,
      sorts: state?.sorts ?? [],
      filters: state?.filters ?? {},
      ...(datasetId ? { dataset_id: datasetId } : {}),
    }),
    signal,
  });
  return readQueryResponse<QueryRunResponse>(response);
}

/** Request one SQL result page from the local demo worker. */
async function fetchQueryRows(request: QueryRowsRequest, signal?: AbortSignal): Promise<QueryRowBlock> {
  const response = await fetch("/api/example/query/rows", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
    signal,
  });
  return readQueryResponse<QueryRowBlock>(response);
}

/** Fetch one formatted page from the local demo's stored SQL result. */
async function fetchDemoJsonPage(request: QueryRowsRequest, signal?: AbortSignal): Promise<JsonResultPage> {
  return readQueryResponse<JsonResultPage>(
    await fetch("/api/example/query/json", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
      signal,
    }),
  );
}

/** Prepare a one-time demo download with the grid's current order and filters. */
async function fetchDemoExport(
  format: ExportFormat,
  resultId: string,
  state: ResultViewState,
  signal?: AbortSignal,
): Promise<ExportLink> {
  const response = await fetch(`/api/example/query/export/${format}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ result_id: resultId, ...state }),
    signal,
  });
  return readExportLink(response);
}

/** Keep the generated-file demo on its existing API routes. */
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
    return readQueryResponse(
      await fetch("/api/example/query/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(definition),
        signal,
      }),
    );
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
