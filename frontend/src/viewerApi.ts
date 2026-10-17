import type { ResultSchema, DemoSourceInfo } from "./apiMetadata";
import { fetchDemoSource, fetchExampleSchema, fetchQueryValues } from "./apiMetadata";
import type { ValueOptionsResult } from "./filterTypes";
import { fetchDemoJsonPage, type FetchJsonPage, type JsonResultPage } from "./jsonResultApi";
import { fetchQueryRows, fetchQueryRun, readQueryResponse, type QueryRowBlock, type QueryRowsRequest, type QueryRunResponse } from "./queryDatasource";

type HostedReader = { format: "parquet" } | { format: "csv" } | { format: "json"; layout: "auto" | "newline_delimited" };
type HostedSourceInfo = { kind: "viewer_file"; filename: string; size_bytes: number; reader: HostedReader };
export type ViewerSourceInfo = DemoSourceInfo | HostedSourceInfo;

export type ViewerApi = {
  fetchSource: (signal?: AbortSignal) => Promise<ViewerSourceInfo>;
  fetchSchema: (signal?: AbortSignal) => Promise<ResultSchema>;
  fetchRun: (sql: string, signal?: AbortSignal) => Promise<QueryRunResponse>;
  fetchRows: (request: QueryRowsRequest, signal?: AbortSignal) => Promise<QueryRowBlock>;
  fetchJson: FetchJsonPage;
  fetchValues: (resultId: string, column: string) => Promise<ValueOptionsResult>;
};

/** Keep the generated-file demo on its existing API routes. */
export const demoApi: ViewerApi = {
  fetchSource: fetchDemoSource,
  fetchSchema: fetchExampleSchema,
  fetchRun: fetchQueryRun,
  fetchRows: fetchQueryRows,
  fetchJson: fetchDemoJsonPage,
  fetchValues: fetchQueryValues,
};

/** Bind all hosted viewer requests to one in-memory bearer token. */
export function createHostedApi(token: string): ViewerApi {
  const authorization = { Authorization: `Bearer ${token}` };
  const jsonHeaders = { ...authorization, "Content-Type": "application/json" };
  return {
    async fetchSource(signal) {
      const response = await fetch("/api/viewer/source", { headers: authorization, signal });
      const source = await readQueryResponse<Omit<HostedSourceInfo, "kind">>(response);
      return { kind: "viewer_file", ...source };
    },
    async fetchSchema(signal) {
      return readQueryResponse<ResultSchema>(await fetch("/api/viewer/schema", { headers: authorization, signal }));
    },
    async fetchRun(sql, signal) {
      return readQueryResponse<QueryRunResponse>(await fetch("/api/viewer/query/run", {
        method: "POST",
        headers: jsonHeaders,
        body: JSON.stringify({ sql, start_row: 0, end_row: 50, sorts: [], filters: {} }),
        signal,
      }));
    },
    async fetchRows(request, signal) {
      return readQueryResponse<QueryRowBlock>(await fetch("/api/viewer/query/rows", {
        method: "POST", headers: jsonHeaders, body: JSON.stringify(request), signal,
      }));
    },
    async fetchJson(request, signal): Promise<JsonResultPage> {
      return readQueryResponse<JsonResultPage>(await fetch("/api/viewer/query/json", {
        method: "POST", headers: jsonHeaders, body: JSON.stringify(request), signal,
      }));
    },
    async fetchValues(resultId, column) {
      return readQueryResponse<ValueOptionsResult>(await fetch("/api/viewer/query/values", {
        method: "POST", headers: jsonHeaders, body: JSON.stringify({ result_id: resultId, column }),
      }));
    },
  };
}
