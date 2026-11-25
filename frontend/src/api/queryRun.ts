import { INITIAL_ROW_BLOCK_SIZE, type FileQueryRunRequest, type QueryRunBody } from "./types";

/** Encode the initial query page, grid defaults, and optional file dataset. */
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
