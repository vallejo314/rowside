import { describe, expect, it } from "vitest";
import type { QueryRunResponse } from "../api/contracts";
import { createViewerQueryState, viewerQueryReducer } from "./queryState";

const defaultSql = "SELECT * FROM data";
const response: QueryRunResponse = {
  result_id: "result-1",
  block: { columns: [{ name: "id", data_type: "BIGINT" }], rows: [[1]], start_row: 0, end_of_result: true },
};

describe("viewer query state", () => {
  it("keeps successful SQL and its dataset with the result when the draft changes", () => {
    const executed = viewerQueryReducer(createViewerQueryState(defaultSql), {
      type: "querySucceeded",
      sql: defaultSql,
      datasetId: "dataset-1",
      response,
    });
    const edited = viewerQueryReducer(executed, { type: "setSqlDraft", sql: "SELECT count(*) FROM data" });

    expect(edited.sqlDraft).toBe("SELECT count(*) FROM data");
    expect(edited.queryResult).toBe(executed.queryResult);
    expect(edited.queryResult).toEqual({
      sql: defaultSql,
      datasetId: "dataset-1",
      resultId: response.result_id,
      firstBlock: response.block,
    });
  });

  it("accepts a completed query without replacing a draft edited during the run", () => {
    const edited = createViewerQueryState("SELECT count(*) FROM data");
    const completed = viewerQueryReducer(edited, {
      type: "querySucceeded",
      sql: defaultSql,
      datasetId: null,
      response,
    });

    expect(completed.sqlDraft).toBe(edited.sqlDraft);
    expect(completed.queryResult?.sql).toBe(defaultSql);
    expect(completed.queryResult?.datasetId).toBeNull();
  });

  it("clears the previous query and draft when selecting a new dataset", () => {
    const executed = viewerQueryReducer(createViewerQueryState("SELECT id FROM data"), {
      type: "querySucceeded",
      sql: "SELECT id FROM data",
      datasetId: "dataset-1",
      response,
    });

    expect(viewerQueryReducer(executed, { type: "resetQuery", sql: defaultSql })).toEqual({
      sqlDraft: defaultSql,
      queryResult: null,
    });
  });
});
