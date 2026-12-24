/** Request-body encoder for initial SQL runs across file and database APIs. */

import { INITIAL_ROW_BLOCK_SIZE, type FileQueryRunRequest, type QueryRunBody } from "./types";

/**
 * Build the JSON payload for an initial SQL run starting at `startRow` (default `0`).
 *
 * Requests `INITIAL_ROW_BLOCK_SIZE` rows, defaults `sorts` to `[]` and
 * `filters` to `{}`, and omits `dataset_id` when `datasetId` is falsy.
 */
function queryRunBody({ sql, state, datasetId, startRow = 0 }: FileQueryRunRequest): QueryRunBody {
  return {
    sql,
    start_row: startRow,
    end_row: startRow + INITIAL_ROW_BLOCK_SIZE,
    sorts: state?.sorts ?? [],
    filters: state?.filters ?? {},
    ...(datasetId ? { dataset_id: datasetId } : {}),
  };
}

export { queryRunBody };
