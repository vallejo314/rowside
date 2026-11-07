import _ from "lodash";
import type { ExportLink } from "./contracts";

const EXPIRED_RESULT_MESSAGE = "This SQL result expired. Run the query again.";

class ExpiredResultError extends Error {}

class ApiRequestError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

/** Decode an API response and surface a useful expired-result message. */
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
    throw new ApiRequestError(
      typeof detail === "string" ? detail : `SQL request failed (${response.status}).`,
      response.status,
    );
  }
  return response.json() as Promise<T>;
}

/** Surface API details while keeping the response shape typed at this boundary. */
async function readMetadataResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null);
    const detail = _errorDetail(payload);
    throw new Error(typeof detail === "string" ? detail : `Metadata request failed (${response.status}).`);
  }
  return response.json() as Promise<T>;
}

async function readExportLink(response: Response): Promise<ExportLink> {
  if (response.ok && response.headers.get("Content-Type")?.toLowerCase().startsWith("text/csv")) {
    throw new Error("Restart hosted-demo to enable export downloads, then reopen the file card.");
  }
  if (
    response.status === 422 &&
    isUnsupportedExportFormat(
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

function isUnsupportedExportFormat(payload: unknown): boolean {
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
