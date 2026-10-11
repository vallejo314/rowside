import type { IDatasource, IGetRowsParams } from "ag-grid-community";

export type CellValue = string | number | boolean | null;

export type QueryRowBlock = {
  columns: Array<{ name: string; data_type: string }>;
  rows: CellValue[][];
  start_row: number;
  end_of_result: boolean;
};

export type QueryRow = Record<string, CellValue>;

/** Request one SQL result page from the local demo worker. */
export async function fetchQueryRows(sql: string, startRow: number, endRow: number, signal?: AbortSignal): Promise<QueryRowBlock> {
  const response = await fetch("/api/example/query/rows", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sql, start_row: startRow, end_row: endRow }),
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
  let destroyed = false;
  let pendingCount = 0;
  const pending = new Set<AbortController>();

  return {
    getRows(params: IGetRowsParams<QueryRow>) {
      const controller = new AbortController();
      pending.add(controller);
      pendingCount += 1;
      onLoading(true);
      const blockPromise = params.startRow === 0 && params.endRow === 50
        ? Promise.resolve(firstBlock)
        : fetchQueryRows(sql, params.startRow, params.endRow, controller.signal);
      void blockPromise.then((block) => {
        if (destroyed) return;
        if (block.start_row !== params.startRow || block.columns.length !== firstBlock.columns.length) {
          throw new Error("The SQL result changed while loading rows. Run the query again.");
        }
        const rows = block.rows.map((cells) => {
          if (cells.length !== block.columns.length) throw new Error("The SQL result returned an invalid row.");
          return Object.fromEntries(cells.map((cell, index) => [`c${index}`, cell]));
        });
        params.successCallback(rows, block.end_of_result ? params.startRow + rows.length : undefined);
        onError(null);
      }).catch((error: unknown) => {
        if (destroyed) return;
        params.failCallback();
        onError(error instanceof Error ? error.message : "Could not load SQL rows.");
      }).finally(() => {
        pending.delete(controller);
        pendingCount -= 1;
        if (!destroyed && pendingCount === 0) onLoading(false);
      });
    },
    destroy() {
      destroyed = true;
      for (const controller of pending) controller.abort();
    },
  };
}
