/** AG Grid `IDatasource` adapter for paging materialized SQL snapshots. */

import { type IDatasource, type IGetRowsParams } from "ag-grid-community";
import _ from "lodash";
import {
  INITIAL_ROW_BLOCK_SIZE,
  type StringFilterModel,
  type ResultViewState,
  type QueryRow,
  type QueryRowBlock,
  type FetchQueryRows,
} from "../api/types";
import { fetchQueryRows } from "../api/demoApi";
import { EXPIRED_RESULT_MESSAGE, ExpiredResultError } from "../api/responses";
import {
  type GridRowPage,
  readRowPage,
  ResultChangedError,
  GRID_RESULT_CHANGED_MESSAGE,
  INVALID_ROW_PAGE_MESSAGE,
} from "./rowPage";

type PendingRead = { controller: AbortController; fail: () => void };
type QueryDatasource = IDatasource & { resetErrors: () => void };
type QueryDatasourceOptions = {
  resultId: string;
  firstBlock: QueryRowBlock;
  onError: (message: string | null) => void;
  onLoading: (loading: boolean) => void;
  fetchRows?: FetchQueryRows;
  firstBlockState?: ResultViewState;
};

/**
 * Create an AG Grid infinite datasource backed by `firstBlock` and `fetchRows`.
 *
 * Serves `firstBlock` directly when a request matches `firstBlockState` and
 * the initial block bounds (`firstBlock.start_row` through `+ INITIAL_ROW_BLOCK_SIZE`),
 * disabling reuse if `firstBlock` fails validation. Aborts superseded reads
 * when sorts/filters change or `destroy()` runs, latches `ExpiredResultError`
 * or `ResultChangedError` as terminal, and clears retryable block errors via
 * `resetErrors()`.
 */
function createQueryDatasource({
  resultId,
  firstBlock,
  onError,
  onLoading,
  fetchRows = fetchQueryRows,
  firstBlockState = { sorts: [], filters: {} },
}: QueryDatasourceOptions): QueryDatasource {
  let activeQuery: ResultViewState | null = null;
  let revision = 0;
  let destroyed = false;
  let terminalError: string | null = null;
  let firstBlockUsable = true;
  const initialState = structuredClone(firstBlockState);
  const initialLastRow = _knownLastRow(firstBlock);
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
      if (queryChanged && current()) onError(null);
      if (!current()) {
        fail();
        return;
      }
      onLoading(true);
      const request = { result_id: resultId, start_row: params.startRow, end_row: params.endRow, ...state };
      const useFirstBlock =
        firstBlockUsable &&
        _.isEqual(state, initialState) &&
        params.startRow === firstBlock.start_row &&
        params.endRow === firstBlock.start_row + INITIAL_ROW_BLOCK_SIZE;
      void Promise.resolve()
        .then(() => (current() ? (useFirstBlock ? firstBlock : fetchRows(request, controller.signal)) : undefined))
        .then((block) => {
          if (!current()) {
            fail();
            return;
          }
          let page: GridRowPage;
          try {
            page = readRowPage(block, {
              columns: firstBlock.columns,
              startRow: params.startRow,
              endRow: params.endRow,
            });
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
          const lastRow = page.lastRow ?? (_.isEqual(state, initialState) ? initialLastRow : undefined);
          params.successCallback(page.rows, lastRow);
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

function _knownLastRow(firstBlock: QueryRowBlock): number | undefined {
  if (!firstBlock?.end_of_result) return undefined;
  try {
    return readRowPage(firstBlock, {
      columns: firstBlock.columns,
      startRow: firstBlock.start_row,
      endRow: firstBlock.start_row + INITIAL_ROW_BLOCK_SIZE,
    }).lastRow;
  } catch {
    return undefined;
  }
}

function _retire(reads: readonly PendingRead[]): void {
  for (const read of reads) {
    read.controller.abort();
    read.fail();
  }
}

export { type QueryDatasourceOptions, createQueryDatasource };
