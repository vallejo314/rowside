import type { IDatasource, IGetRowsParams } from "ag-grid-community";
import type { StringFilterModel } from "./filterTypes";

export type CellValue = string | number | boolean | null;

export type QueryRowBlock = {
  columns: Array<{ name: string; data_type: string }>;
  rows: CellValue[][];
  start_row: number;
  end_of_result: boolean;
};

export type QueryRow = Record<string, CellValue>;

export type QueryRowsRequest = {
  result_id: string;
  start_row: number;
  end_row: number;
  sorts: Array<{ column: string; direction: "asc" | "desc" }>;
  filters: Record<string, StringFilterModel>;
};

export type GridState = Pick<QueryRowsRequest, "sorts" | "filters">;

export type QueryRunResponse = {
  result_id: string;
  block: QueryRowBlock;
};

export type FetchQueryRows = (request: QueryRowsRequest, signal?: AbortSignal) => Promise<QueryRowBlock>;

export const EXPIRED_RESULT_MESSAGE = "This SQL result expired. Run the query again.";

/** Store one SQL result and return its first grid block. */
export async function fetchQueryRun(sql: string, signal?: AbortSignal): Promise<QueryRunResponse> {
  const response = await fetch("/api/example/query/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sql, start_row: 0, end_row: 50, sorts: [], filters: {} }),
    signal,
  });
  return readQueryResponse<QueryRunResponse>(response);
}

/** Request one SQL result page from the local demo worker. */
export async function fetchQueryRows(request: QueryRowsRequest, signal?: AbortSignal): Promise<QueryRowBlock> {
  const response = await fetch("/api/example/query/rows", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
    signal,
  });
  return readQueryResponse<QueryRowBlock>(response);
}

/** Feed positional SQL results into an infinite grid with stable column keys. */
export function createQueryDatasource(
  resultId: string,
  firstBlock: QueryRowBlock,
  onError: (message: string | null) => void,
  onLoading: (loading: boolean) => void,
  fetchRows: FetchQueryRows = fetchQueryRows,
  onGridStateChange?: (state: GridState) => void,
): IDatasource {
  let activeQuery: string | null = null;
  let revision = 0;
  let destroyed = false;
  let expired = false;
  let activePending = 0;
  const pending = new Set<AbortController>();

  return {
    getRows(params: IGetRowsParams<QueryRow>) {
      if (destroyed || expired) {
        params.failCallback();
        return;
      }
      const sorts = params.sortModel.map(({ colId, sort }) => ({ column: colId, direction: sort }));
      const filters = (params.filterModel ?? {}) as Record<string, StringFilterModel>;
      const queryKey = JSON.stringify([sorts, filters]);
      if (queryKey !== activeQuery) {
        activeQuery = queryKey;
        onGridStateChange?.({ sorts, filters: structuredClone(filters) });
        revision += 1;
        activePending = 0;
        for (const controller of pending) controller.abort();
        onError(null);
      }
      const requestRevision = revision;
      const controller = new AbortController();
      pending.add(controller);
      activePending += 1;
      onLoading(true);
      const request = { result_id: resultId, start_row: params.startRow, end_row: params.endRow, sorts, filters };
      const unchangedFirstPage = sorts.length === 0 && Object.keys(filters).length === 0
        && params.startRow === 0 && params.endRow === 50;
      const blockPromise = unchangedFirstPage
        ? Promise.resolve(firstBlock)
        : fetchRows(request, controller.signal);
      void blockPromise.then((block) => {
        if (destroyed || expired || requestRevision !== revision) {
          params.failCallback();
          return;
        }
        if (block.start_row !== params.startRow || block.columns.length !== firstBlock.columns.length
          || block.columns.some((column, index) => column.name !== firstBlock.columns[index].name
            || column.data_type !== firstBlock.columns[index].data_type)) {
          throw new Error("The SQL result changed while loading rows. Run the query again.");
        }
        const rows = block.rows.map((cells) => {
          if (cells.length !== block.columns.length) throw new Error("The SQL result returned an invalid row.");
          return Object.fromEntries(cells.map((cell, index) => [`c${index}`, cell]));
        });
        params.successCallback(rows, block.end_of_result ? params.startRow + rows.length : undefined);
        onError(null);
      }).catch((error: unknown) => {
        if (error instanceof ExpiredResultError) {
          expired = true;
          for (const pendingController of pending) pendingController.abort();
        }
        params.failCallback();
        if (!destroyed) {
          if (expired) onError(EXPIRED_RESULT_MESSAGE);
          else if (requestRevision === revision) {
            onError(error instanceof Error ? error.message : "Could not load SQL rows.");
          }
        }
      }).finally(() => {
        pending.delete(controller);
        if (!destroyed && requestRevision === revision) {
          activePending -= 1;
          if (activePending === 0) onLoading(false);
        }
      });
    },
    destroy() {
      destroyed = true;
      revision += 1;
      for (const controller of pending) controller.abort();
    },
  };
}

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
