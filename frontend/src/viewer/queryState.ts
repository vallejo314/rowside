import type { QueryRowBlock, QueryRunResponse } from "../api/contracts";

export type ExecutedQueryResult = {
  sql: string;
  datasetId: string | null;
  resultId: string;
  firstBlock: QueryRowBlock;
};

export type ViewerQueryState = {
  sqlDraft: string;
  queryResult: ExecutedQueryResult | null;
};

export type ViewerQueryAction =
  | { type: "setSqlDraft"; sql: string }
  | { type: "querySucceeded"; sql: string; datasetId: string | null; response: QueryRunResponse }
  | { type: "resetQuery"; sql: string };

export function createViewerQueryState(sql: string): ViewerQueryState {
  return { sqlDraft: sql, queryResult: null };
}

/** Keep the submitted SQL with its result while the draft changes independently. */
export function viewerQueryReducer(state: ViewerQueryState, action: ViewerQueryAction): ViewerQueryState {
  switch (action.type) {
    case "setSqlDraft":
      return { ...state, sqlDraft: action.sql };
    case "querySucceeded":
      return {
        ...state,
        queryResult: {
          sql: action.sql,
          datasetId: action.datasetId,
          resultId: action.response.result_id,
          firstBlock: action.response.block,
        },
      };
    case "resetQuery":
      return createViewerQueryState(action.sql);
  }
}
