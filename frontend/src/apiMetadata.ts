import type { ValueOptionsResult } from "./filterTypes";

export type ResultSchema = {
  columns: Array<{ name: string; data_type: string }>;
};

export type DemoSourceInfo = {
  kind: "generated" | "slack_file";
  filename: string;
};

/** Identify which fixed local Parquet source the demo API selected. */
export async function fetchDemoSource(signal?: AbortSignal): Promise<DemoSourceInfo> {
  return _readJson<DemoSourceInfo>(await fetch("/api/example/source", { signal }));
}

/** Read ordered Parquet columns for SQL completion, allowing stale requests to be canceled. */
export async function fetchExampleSchema(signal?: AbortSignal): Promise<ResultSchema> {
  return _readJson<ResultSchema>(await fetch("/api/example/schema", { signal }));
}

/** Load distinct choices from a string column in the current SQL result. */
export async function fetchQueryValues(resultId: string, column: string): Promise<ValueOptionsResult> {
  return _readJson<ValueOptionsResult>(await fetch("/api/example/query/values", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ result_id: resultId, column }),
  }));
}

/** Surface API details while keeping the response shape typed at this boundary. */
async function _readJson<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null);
    const detail = payload && typeof payload === "object" && "detail" in payload ? payload.detail : null;
    throw new Error(typeof detail === "string" ? detail : `Metadata request failed (${response.status}).`);
  }
  return response.json() as Promise<T>;
}
