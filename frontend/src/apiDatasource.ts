import type { IDatasource, IGetRowsParams } from "ag-grid-community";
import type { OrderRow } from "./orderTypes";
import type { StringFilterModel } from "./filterTypes";

type CellValue = string | number | boolean | null;

type ApiRowBlock = {
  columns: Array<{ name: string; data_type: string }>;
  rows: CellValue[][];
  start_row: number;
  end_of_result: boolean;
};

type RowRequest = {
  start_row: number;
  end_row: number;
  sorts: Array<{ column: string; direction: "asc" | "desc" }>;
  filters: Record<string, StringFilterModel>;
};

export type RequestRows = (request: RowRequest, signal: AbortSignal) => Promise<ApiRowBlock>;

type DatasourceOptions = {
  onError: (message: string | null) => void;
  onLoading: (loading: boolean) => void;
  requestRows?: RequestRows;
};

/** Fetch row blocks for AG Grid and discard responses from older sort/filter states. */
export function createApiDatasource({ onError, onLoading, requestRows = fetchRows }: DatasourceOptions): IDatasource {
  let activeQuery: string | null = null;
  let revision = 0;
  let destroyed = false;
  let activePending = 0;
  const pending = new Set<AbortController>();
  const failedRanges = new Map<string, string>();

  return {
    getRows(params: IGetRowsParams<OrderRow>) {
      if (destroyed) {
        params.failCallback();
        return;
      }
      const request = _toRequest(params);
      const query = JSON.stringify([request.sorts, request.filters]);
      if (query !== activeQuery) {
        activeQuery = query;
        revision += 1;
        activePending = 0;
        failedRanges.clear();
        for (const controller of pending) {
          controller.abort();
        }
        onError(null);
        onLoading(true);
      }
      const requestRevision = revision;
      const rangeKey = `${request.start_row}:${request.end_row}`;
      const controller = new AbortController();
      pending.add(controller);
      activePending += 1;

      const finishCurrent = () => {
        activePending -= 1;
        if (activePending === 0) {
          onLoading(false);
        }
      };
      const fail = (error: unknown) => {
        if (!destroyed && requestRevision === revision) {
          const message = error instanceof Error ? error.message : "Could not load rows.";
          failedRanges.set(rangeKey, message);
          onError(message);
          finishCurrent();
        }
        params.failCallback();
      };

      void Promise.resolve()
        .then(() => requestRows(request, controller.signal))
        .then((block) => {
          if (destroyed || requestRevision !== revision) {
            params.failCallback();
            return;
          }
          let rows: OrderRow[];
          try {
            if (block.start_row !== request.start_row) {
              throw new Error("The row API returned the wrong range.");
            }
            rows = _decodeRows(block);
          } catch (error) {
            fail(error);
            return;
          }
          params.successCallback(rows, block.end_of_result ? request.start_row + rows.length : undefined);
          if (destroyed || requestRevision !== revision) {
            return;
          }
          if (failedRanges.delete(rangeKey)) {
            onError(failedRanges.values().next().value ?? null);
          }
          finishCurrent();
        }, fail)
        .finally(() => pending.delete(controller));
    },
    destroy() {
      destroyed = true;
      revision += 1;
      for (const controller of pending) {
        controller.abort();
      }
    },
  };
}

/** POST one bounded block request to the local viewer API. */
export async function fetchRows(request: RowRequest, signal: AbortSignal): Promise<ApiRowBlock> {
  const response = await fetch("/api/example/rows", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
    signal,
  });
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null);
    const detail = payload && typeof payload === "object" && "detail" in payload ? payload.detail : null;
    throw new Error(typeof detail === "string" ? detail : `Row request failed (${response.status}).`);
  }
  return response.json() as Promise<ApiRowBlock>;
}

/** Translate AG Grid's ordered sorts and custom string filters into the API body. */
function _toRequest(params: IGetRowsParams<OrderRow>): RowRequest {
  return {
    start_row: params.startRow,
    end_row: params.endRow,
    sorts: params.sortModel.map(({ colId, sort }) => ({
      column: colId === "createdAt" ? "created_at" : colId,
      direction: sort,
    })),
    filters: (params.filterModel ?? {}) as Record<string, StringFilterModel>,
  };
}

/** Rebuild the fixed orders row shape from positional API cells. */
function _decodeRows(block: ApiRowBlock): OrderRow[] {
  const names = block.columns.map((column) => column.name);
  const index = (name: string) => {
    const position = names.indexOf(name);
    if (position < 0) {
      throw new Error(`The row API omitted ${name}.`);
    }
    return position;
  };
  const idIndex = index("id");
  const statusIndex = index("status");
  const amountIndex = index("amount");
  const createdIndex = index("created_at");
  const noteIndex = index("note");

  return block.rows.map((cells) => {
    const id = cells[idIndex];
    const status = cells[statusIndex];
    const amount = cells[amountIndex];
    const createdAt = cells[createdIndex];
    const note = cells[noteIndex];
    if (
      !_isOrderId(id) ||
      (status !== null && typeof status !== "string") ||
      typeof amount !== "string" ||
      typeof createdAt !== "string" ||
      typeof note !== "string"
    ) {
      throw new Error("The row API returned an unexpected cell value.");
    }
    return { id, status, amount, createdAt: createdAt.slice(0, 16), note };
  });
}

function _isOrderId(value: CellValue): value is number | string {
  return typeof value === "number" ? Number.isSafeInteger(value) : typeof value === "string" && /^-?\d+$/.test(value);
}
