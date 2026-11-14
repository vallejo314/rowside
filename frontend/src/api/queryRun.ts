import { INITIAL_ROW_BLOCK_SIZE, type FileQueryRunRequest, type QueryRunBody } from "./types";

/** Encode the initial query page, grid defaults, and optional file dataset. */
function queryRunBody({ sql, state, datasetId }: FileQueryRunRequest): QueryRunBody {
  return {
    sql,
    start_row: 0,
    end_row: INITIAL_ROW_BLOCK_SIZE,
    sorts: state?.sorts ?? [],
    filters: state?.filters ?? {},
    ...(datasetId ? { dataset_id: datasetId } : {}),
  };
}

export { queryRunBody };
