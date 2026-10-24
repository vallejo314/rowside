import { Factory } from "fishery";
import type { QueryRunResponse } from "./contracts";

const queryRunResponseFactory = Factory.define<QueryRunResponse>(({ sequence }) => ({
  result_id: `result-${sequence}`,
  block: {
    columns: [{ name: "id", data_type: "INTEGER" }],
    rows: [[1]],
    start_row: 0,
    end_of_result: true,
  },
}));

export { queryRunResponseFactory };
