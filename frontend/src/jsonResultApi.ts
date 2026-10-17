import { readQueryResponse, type QueryRowsRequest } from "./queryDatasource";

export type JsonResultPage = {
  records: string[];
  start_row: number;
  end_of_result: boolean;
};

export type FetchJsonPage = (request: QueryRowsRequest, signal?: AbortSignal) => Promise<JsonResultPage>;

export const INVALID_JSON_RECORD_MESSAGE = "This result contains values JSON cannot represent. Adjust the SQL query.";

/** Fetch one formatted page from the local demo's stored SQL result. */
export async function fetchDemoJsonPage(request: QueryRowsRequest, signal?: AbortSignal): Promise<JsonResultPage> {
  return readQueryResponse<JsonResultPage>(await fetch("/api/example/query/json", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
    signal,
  }));
}

/** Validate records without reserializing or rounding their displayed digits. */
export function validateJsonRecords(records: string[]): void {
  for (const record of records) {
    try {
      JSON.parse(record);
    } catch {
      throw new Error(INVALID_JSON_RECORD_MESSAGE);
    }
  }
}
