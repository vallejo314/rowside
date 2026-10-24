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

/** Feed positional SQL results into an infinite grid with stable column keys. */
function createQueryDatasource(
  resultId: string,
  firstBlock: QueryRowBlock,
  onError: (message: string | null) => void,
  onLoading: (loading: boolean) => void,
  fetchRows: FetchQueryRows = fetchQueryRows,
  onResultViewStateChange?: (state: ResultViewState) => void,
  firstBlockState: ResultViewState = { sorts: [], filters: {} },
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
        onResultViewStateChange?.({ sorts, filters: structuredClone(filters) });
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
      const unchangedFirstPage =
        _.isEqual({ sorts, filters }, firstBlockState) &&
        params.startRow === 0 &&
        params.endRow === INITIAL_ROW_BLOCK_SIZE;
      const blockPromise = unchangedFirstPage ? Promise.resolve(firstBlock) : fetchRows(request, controller.signal);
      void blockPromise
        .then((block) => {
          if (destroyed || expired || requestRevision !== revision) {
            params.failCallback();
            return;
          }
          if (
            block.start_row !== params.startRow ||
            block.columns.length !== firstBlock.columns.length ||
            block.columns.some(
              (column, index) =>
                column.name !== firstBlock.columns[index].name ||
                column.data_type !== firstBlock.columns[index].data_type,
            )
          ) {
            throw new Error("The SQL result changed while loading rows. Run the query again.");
          }
          const rows = block.rows.map((cells) => {
            if (cells.length !== block.columns.length) throw new Error("The SQL result returned an invalid row.");
            return Object.fromEntries(cells.map((cell, index) => [`c${index}`, cell]));
          });
          params.successCallback(rows, block.end_of_result ? params.startRow + rows.length : undefined);
          onError(null);
        })
        .catch((error: unknown) => {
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
        })
        .finally(() => {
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

export { createQueryDatasource };
