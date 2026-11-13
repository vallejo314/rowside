import type {
  WorkbookApi,
  WorkbookCatalog,
  WorkbookDataset,
  WorkbookInspection,
  WorkbookPreview,
} from "../workbook/contracts";
import { readMetadataResponse } from "./responses";
import { postJson } from "./jsonRequest";

/** Share the workbook transport between the hosted viewer and the fixed-file demo. */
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
