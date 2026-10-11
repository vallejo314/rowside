import type { ValueOptionsResult } from "./filterTypes";

export type ResultSchema = {
  columns: Array<{ name: string; data_type: string }>;
};

/** Read ordered Parquet columns for SQL completion, allowing stale requests to be canceled. */
export async function fetchExampleSchema(signal?: AbortSignal): Promise<ResultSchema> {
  return _readJson<ResultSchema>(await fetch("/api/example/schema", { signal }));
}

/** Load complete distinct choices only when a string filter opens its picker. */
export async function fetchExampleValues(column: string): Promise<ValueOptionsResult> {
  const query = new URLSearchParams({ column });
  return _readJson<ValueOptionsResult>(await fetch(`/api/example/values?${query}`));
}

/** Load distinct choices from a string column in the current SQL result. */
export async function fetchQueryValues(sql: string, column: string): Promise<ValueOptionsResult> {
  return _readJson<ValueOptionsResult>(await fetch("/api/example/query/values", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sql, column }),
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
