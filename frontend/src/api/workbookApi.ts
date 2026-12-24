/** Workbook HTTP transport shared between the hosted viewer and local demo. */

import type {
  WorkbookApi,
  WorkbookCatalog,
  WorkbookDataset,
  WorkbookInspection,
  WorkbookPreview,
} from "../workbook/types";
import { readMetadataResponse } from "./responses";
import { postJson } from "./jsonRequest";

/** Create a `WorkbookApi` bound to `<prefix>/workbook` (and its action subpaths) with optional auth `headers`. */
function createWorkbookApi(prefix: string, headers: Record<string, string> = {}): WorkbookApi {
  const post = async <T>(path: string, request: unknown, signal?: AbortSignal): Promise<T> =>
    readMetadataResponse<T>(await postJson(`${prefix}/workbook/${path}`, request, { headers, signal }));
  return {
    catalog: async (signal) =>
      readMetadataResponse<WorkbookCatalog>(await fetch(`${prefix}/workbook`, { headers, signal })),
    preview: (request, signal) => post<WorkbookPreview>("preview", request, signal),
    inspect: (request, signal) => post<WorkbookInspection>("inspect", request, signal),
    select: (request, signal) => post<WorkbookDataset>("select", request, signal),
  };
}

export { createWorkbookApi };
