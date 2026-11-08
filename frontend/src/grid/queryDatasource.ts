import { type IDatasource, type IGetRowsParams } from "ag-grid-community";
import _ from "lodash";
import {
  INITIAL_ROW_BLOCK_SIZE,
  type StringFilterModel,
  type ResultViewState,
  type QueryRow,
  type QueryRowBlock,
  type FetchQueryRows,
} from "../api/contracts";
import { fetchQueryRows } from "../api/demoApi";
import { EXPIRED_RESULT_MESSAGE, ExpiredResultError } from "../api/responses";

const GRID_RESULT_CHANGED_MESSAGE = "The SQL result changed while loading rows. Run the query again.";
const INVALID_ROW_PAGE_MESSAGE = "The server returned an invalid row page. Try again.";
type PendingRead = { controller: AbortController; fail: () => void };
type QueryDatasource = IDatasource & { resetErrors: () => void };

class ResultChangedError extends Error {
  constructor() {
    super(GRID_RESULT_CHANGED_MESSAGE);
  }
}

/** Feed positional SQL results into an infinite grid with stable column keys. */
function createQueryDatasource(
  resultId: string,
  firstBlock: QueryRowBlock,
  onError: (message: string | null) => void,
  onLoading: (loading: boolean) => void,
  fetchRows: FetchQueryRows = fetchQueryRows,
  onResultViewStateChange?: (state: ResultViewState) => void,
  firstBlockState: ResultViewState = { sorts: [], filters: {} },
): QueryDatasource {
  let activeQuery: ResultViewState | null = null;
  let revision = 0;
  let destroyed = false;
  let terminalError: string | null = null;
  let firstBlockUsable = true;
  const initialState = structuredClone(firstBlockState);
  const pending = new Map<string, PendingRead>();
  const failures = new Map<string, string>();

  return {
    getRows(params: IGetRowsParams<QueryRow>) {
      if (destroyed || terminalError) {
        params.failCallback();
        return;
      }
      const state: ResultViewState = {
        sorts: params.sortModel.map(({ colId, sort }) => ({ column: colId, direction: sort })),
        filters: structuredClone(params.filterModel ?? {}) as Record<string, StringFilterModel>,
      };
      const queryChanged = !_.isEqual(state, activeQuery);
      const key = `${params.startRow}:${params.endRow}`;
      const previous = pending.get(key);
      const retired = queryChanged ? [...pending.values()] : previous ? [previous] : [];
      if (queryChanged) {
        activeQuery = state;
        revision += 1;
        pending.clear();
        failures.clear();
      }
      const requestRevision = revision;
      const controller = new AbortController();
      let settled = false;
      const fail = () => {
        if (settled) return;
        settled = true;
        params.failCallback();
      };
      const current = () =>
        !destroyed &&
        !terminalError &&
        requestRevision === revision &&
        pending.get(key)?.controller === controller &&
        !controller.signal.aborted;

      // Store the new read before invoking callbacks, which may request another page or query.
      pending.set(key, { controller, fail });
      _retire(retired);
      if (queryChanged && current()) {
        onError(null);
        if (current()) onResultViewStateChange?.(structuredClone(state));
      }
      if (!current()) {
        fail();
        return;
      }
      onLoading(true);
      const request = { result_id: resultId, start_row: params.startRow, end_row: params.endRow, ...state };
      const useFirstBlock =
        firstBlockUsable &&
        _.isEqual(state, initialState) &&
        params.startRow === 0 &&
        params.endRow === INITIAL_ROW_BLOCK_SIZE;
      void Promise.resolve()
        .then(() => (current() ? (useFirstBlock ? firstBlock : fetchRows(request, controller.signal)) : undefined))
        .then((block) => {
          if (!current()) {
            fail();
            return;
          }
          let rows: QueryRow[];
          try {
            rows = _rows(block, firstBlock.columns, params.startRow, params.endRow);
          } catch (error) {
            if (useFirstBlock) firstBlockUsable = false;
            throw error;
          }
          failures.delete(key);
          onError(failures.values().next().value ?? null);
          if (!current()) {
            fail();
            return;
          }
          settled = true;
          params.successCallback(rows, block!.end_of_result ? params.startRow + rows.length : undefined);
        })
        .catch((error: unknown) => {
          // Expiry applies to the result even when an older filter request reports it.
          if (
            !destroyed &&
            (error instanceof ExpiredResultError || (current() && error instanceof ResultChangedError))
          ) {
            terminalError = error instanceof ExpiredResultError ? EXPIRED_RESULT_MESSAGE : GRID_RESULT_CHANGED_MESSAGE;
            const reads = [...pending.values()];
            pending.clear();
            _retire(reads);
            if (!destroyed) onLoading(false);
            if (!destroyed) onError(terminalError);
          } else if (current()) {
            const message =
              error instanceof SyntaxError
                ? INVALID_ROW_PAGE_MESSAGE
                : error instanceof Error
                  ? error.message
                  : "Could not load SQL rows.";
            failures.set(key, message);
            onError(message);
          }
          fail();
        })
        .finally(() => {
          if (pending.get(key)?.controller === controller) {
            pending.delete(key);
            if (!destroyed && pending.size === 0) onLoading(false);
          }
        });
    },
    resetErrors() {
      if (destroyed || terminalError) return;
      failures.clear();
      onError(null);
    },
    destroy() {
      destroyed = true;
      revision += 1;
      const reads = [...pending.values()];
      pending.clear();
      _retire(reads);
    },
  };
}

function _retire(reads: readonly PendingRead[]): void {
  for (const read of reads) {
    read.controller.abort();
    read.fail();
  }
}

function _rows(
  block: QueryRowBlock | undefined,
  columns: QueryRowBlock["columns"],
  start: number,
  end: number,
): QueryRow[] {
  if (
    !block ||
    !Array.isArray(block.columns) ||
    !Array.isArray(block.rows) ||
    typeof block.end_of_result !== "boolean" ||
    !Number.isSafeInteger(block.start_row) ||
    block.start_row < 0 ||
    block.columns.some(
      (column) => !column || typeof column.name !== "string" || typeof column.data_type !== "string",
    ) ||
    block.rows.length > end - start ||
    (!block.end_of_result && block.rows.length !== end - start)
  )
    throw new Error(INVALID_ROW_PAGE_MESSAGE);
  if (
    block.start_row !== start ||
    block.columns.length !== columns.length ||
    block.columns.some(
      (column, index) => column.name !== columns[index].name || column.data_type !== columns[index].data_type,
    )
  )
    throw new ResultChangedError();
  return block.rows.map((cells) => {
    if (
      !Array.isArray(cells) ||
      cells.length !== columns.length ||
      cells.some(
        (cell) =>
          cell !== null &&
          typeof cell !== "string" &&
          typeof cell !== "boolean" &&
          !(typeof cell === "number" && Number.isFinite(cell)),
      )
    )
      throw new Error(INVALID_ROW_PAGE_MESSAGE);
    return Object.fromEntries(cells.map((cell, index) => [`c${index}`, cell]));
  });
}

export { createQueryDatasource, GRID_RESULT_CHANGED_MESSAGE, INVALID_ROW_PAGE_MESSAGE };
