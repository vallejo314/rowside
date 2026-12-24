/**
 * Response decoders and HTTP error classes shared across viewer API clients.
 *
 * Normalizes FastAPI `detail` payloads (string, object `message`, or
 * `excel_import` failure detail) and distinguishes expired SQL snapshots from
 * general request errors.
 */

import _ from "lodash";
import type { ExportLink } from "./types";

const EXPIRED_RESULT_MESSAGE = "This SQL result expired. Run the query again.";

/** Thrown when a server-side SQL snapshot expired (`HTTP 410` outside `excel_import` errors). */
class ExpiredResultError extends Error {}

/** HTTP error carrying the server's status code and extracted detail message. */
class ApiRequestError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

/**
 * Decode a query-endpoint JSON response, throwing `ExpiredResultError` or `ApiRequestError` on failure.
 *
 * Throws `ExpiredResultError` on HTTP `410` unless `detail.kind === "excel_import"`
 * (which falls through as `ApiRequestError`), and surfaces a service-unavailable
 * fallback message when a `404` body carries no detail.
 */
async function readQueryResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null);
    const detail = _errorDetail(payload);
    if (response.status === 404) {
      throw new ApiRequestError(detail ?? "The SQL API is unavailable. Check that the viewer service is running.", 404);
    }
    if (response.status === 410 && _.get(payload, "detail.kind") !== "excel_import") {
      throw new ExpiredResultError(EXPIRED_RESULT_MESSAGE);
    }
    throw new ApiRequestError(detail ?? `SQL request failed (${response.status}).`, response.status);
  }
  return response.json() as Promise<T>;
}

/** Decode a metadata-endpoint JSON response, throwing `ApiRequestError` with server detail on failure. */
async function readMetadataResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null);
    const detail = _errorDetail(payload);
    throw new ApiRequestError(detail ?? `Metadata request failed (${response.status}).`, response.status);
  }
  return response.json() as Promise<T>;
}

/**
 * Decode a prepared export-link response, detecting outdated backend servers before `readQueryResponse`.
 *
 * Rejects with restart guidance if an older backend returns a successful
 * `text/csv` response or a `422` `literal_error` on `["path", "format"]`.
 */
async function readExportLink(response: Response): Promise<ExportLink> {
  if (response.ok && response.headers.get("Content-Type")?.toLowerCase().startsWith("text/csv")) {
    throw new Error("Restart hosted-demo to enable export downloads, then reopen the file card.");
  }
  if (
    response.status === 422 &&
    _isUnsupportedExportFormat(
      await response
        .clone()
        .json()
        .catch(() => null),
    )
  ) {
    throw new Error("Restart hosted-demo to enable this export format, then reopen the file card.");
  }
  return readQueryResponse<ExportLink>(response);
}

function _isUnsupportedExportFormat(payload: unknown): boolean {
  const details: unknown = _.get(payload, "detail");
  return (
    Array.isArray(details) &&
    details.some(
      (issue: unknown) =>
        _.get(issue, "type") === "literal_error" && _.isEqual(_.get(issue, "loc"), ["path", "format"]),
    )
  );
}

function _errorDetail(payload: unknown): string | null {
  const detail: unknown = _.get(payload, "detail");
  if (typeof detail === "string") return detail;
  const message: unknown = _.get(detail, "message");
  if (typeof message === "string") return message;
  const workbookDetail: unknown = _.get(detail, "kind") === "excel_import" ? _.get(detail, "detail") : null;
  return typeof workbookDetail === "string" ? workbookDetail : null;
}

export {
  EXPIRED_RESULT_MESSAGE,
  readQueryResponse,
  ExpiredResultError,
  ApiRequestError,
  readMetadataResponse,
  readExportLink,
};
