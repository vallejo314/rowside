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
  sql: string;
  start_row: number;
  end_row: number;
  sorts: Array<{ column: string; direction: "asc" | "desc" }>;
  filters: Record<string, StringFilterModel>;
};

/** Request one SQL result page from the local demo worker. */
export async function fetchQueryRows(request: QueryRowsRequest, signal?: AbortSignal): Promise<QueryRowBlock> {
  const response = await fetch("/api/example/query/rows", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
    signal,
  });
  if (!response.ok) {
    if (response.status === 404) {
      throw new Error("The SQL API is unavailable. Restart the demo API with the current code.");
    }
    const payload: unknown = await response.json().catch(() => null);
    const detail = payload && typeof payload === "object" && "detail" in payload ? payload.detail : null;
    throw new Error(typeof detail === "string" ? detail : `SQL request failed (${response.status}).`);
  }
  return response.json() as Promise<QueryRowBlock>;
}

/** Feed positional SQL results into an infinite grid with stable column keys. */
export function createQueryDatasource(
  sql: string,
  firstBlock: QueryRowBlock,
  onError: (message: string | null) => void,
  onLoading: (loading: boolean) => void,
): IDatasource {
  let activeQuery: string | null = null;
  let revision = 0;
  let destroyed = false;
  let activePending = 0;
  const pending = new Set<AbortController>();

  return {
    getRows(params: IGetRowsParams<QueryRow>) {
      if (destroyed) {
        params.failCallback();
        return;
      }
      const sorts = params.sortModel.map(({ colId, sort }) => ({ column: colId, direction: sort }));
      const filters = (params.filterModel ?? {}) as Record<string, StringFilterModel>;
      const queryKey = JSON.stringify([sorts, filters]);
      if (queryKey !== activeQuery) {
        activeQuery = queryKey;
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
      const request = { sql, start_row: params.startRow, end_row: params.endRow, sorts, filters };
      const unchangedFirstPage = sorts.length === 0 && Object.keys(filters).length === 0
        && params.startRow === 0 && params.endRow === 50;
      const blockPromise = unchangedFirstPage
        ? Promise.resolve(firstBlock)
        : fetchQueryRows(request, controller.signal);
      void blockPromise.then((block) => {
        if (destroyed || requestRevision !== revision) {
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
        params.failCallback();
        if (!destroyed && requestRevision === revision) {
          onError(error instanceof Error ? error.message : "Could not load SQL rows.");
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
