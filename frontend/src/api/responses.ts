import type { ExportLink } from "./contracts";

export const EXPIRED_RESULT_MESSAGE = "This SQL result expired. Run the query again.";

/** Decode an API response and surface a useful expired-result message. */
export async function readQueryResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    if (response.status === 410) throw new ExpiredResultError(EXPIRED_RESULT_MESSAGE);
    if (response.status === 404) {
      throw new Error("The SQL API is unavailable. Check that the viewer service is running.");
    }
    const payload: unknown = await response.json().catch(() => null);
    const detail = payload && typeof payload === "object" && "detail" in payload ? payload.detail : null;
    throw new Error(typeof detail === "string" ? detail : `SQL request failed (${response.status}).`);
  }
  return response.json() as Promise<T>;
}

export class ExpiredResultError extends Error {}

/** Surface API details while keeping the response shape typed at this boundary. */
export async function readMetadataResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null);
    const detail = payload && typeof payload === "object" && "detail" in payload ? payload.detail : null;
    throw new Error(typeof detail === "string" ? detail : `Metadata request failed (${response.status}).`);
  }
  return response.json() as Promise<T>;
}

export async function readExportLink(response: Response): Promise<ExportLink> {
  if (response.ok && response.headers.get("Content-Type")?.toLowerCase().startsWith("text/csv")) {
    throw new Error("Restart hosted-demo to enable export downloads, then reopen the file card.");
  }
  return readQueryResponse<ExportLink>(response);
}
