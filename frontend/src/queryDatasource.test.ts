import type { GridApi, IGetRowsParams } from "ag-grid-community";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { StringFilterModel } from "./filterTypes";
import { createQueryDatasource, EXPIRED_RESULT_MESSAGE, fetchQueryRun, type QueryRow, type QueryRowBlock, type QueryRowsRequest } from "./queryDatasource";

const RESULT_ID = "a".repeat(32);

const firstBlock: QueryRowBlock = {
  columns: [{ name: "total", data_type: "BIGINT" }, { name: "status", data_type: "VARCHAR" }],
  rows: [[4, "active"]],
  start_row: 0,
  end_of_result: false,
};

describe("SQL datasource", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("runs SQL once and returns a result ID with the first block", async () => {
    const result = { result_id: RESULT_ID, block: firstBlock };
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(result)));
    vi.stubGlobal("fetch", fetchMock);

    expect(await fetchQueryRun("SELECT * FROM data")).toEqual(result);
    expect(fetchMock).toHaveBeenCalledWith("/api/example/query/run", expect.objectContaining({
      body: JSON.stringify({ sql: "SELECT * FROM data", start_row: 0, end_row: 50, sorts: [], filters: {} }),
    }));
  });

  it("surfaces the preview limit when Run is too large", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(
      JSON.stringify({ detail: "Result exceeds 100,000 rows; add WHERE or LIMIT" }), { status: 413 },
    )));

    await expect(fetchQueryRun("SELECT * FROM data")).rejects.toThrow("Result exceeds 100,000 rows");
  });

  it("uses the Run response for the first page and maps later positional cells", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      ...firstBlock,
      rows: [[9, null]],
      start_row: 50,
      end_of_result: true,
    }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const onError = vi.fn();
    const onLoading = vi.fn();
    const datasource = createQueryDatasource(RESULT_ID, firstBlock, onError, onLoading);
    expect(await load(datasource, 0, 50)).toEqual({ rows: [{ c0: 4, c1: "active" }], lastRow: undefined });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(await load(datasource, 50, 100)).toEqual({ rows: [{ c0: 9, c1: null }], lastRow: 51 });
    expect(fetchMock).toHaveBeenCalledWith("/api/example/query/rows", expect.objectContaining({
      body: JSON.stringify({ result_id: RESULT_ID, start_row: 50, end_row: 100, sorts: [], filters: {} }),
    }));
    expect(onError).toHaveBeenCalledWith(null);
    await vi.waitFor(() => expect(onLoading).toHaveBeenLastCalledWith(false));
  });

  it("sends ordered sorts and fetches a new first page", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ...firstBlock, rows: [[9, "active"]] })));
    vi.stubGlobal("fetch", fetchMock);
    const datasource = createQueryDatasource(RESULT_ID, firstBlock, vi.fn(), vi.fn());
    const sorts = [{ colId: "status", sort: "asc" as const }, { colId: "total", sort: "desc" as const }];

    expect(await load(datasource, 0, 50, sorts)).toEqual({ rows: [{ c0: 9, c1: "active" }], lastRow: undefined });
    expect(fetchMock).toHaveBeenCalledWith("/api/example/query/rows", expect.objectContaining({
      body: JSON.stringify({
        result_id: RESULT_ID,
        start_row: 0,
        end_row: 50,
        sorts: [{ column: "status", direction: "asc" }, { column: "total", direction: "desc" }],
        filters: {},
      }),
    }));
  });

  it("sends filters and refetches the first page instead of using the unfiltered Run response", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ...firstBlock, rows: [[2, "active"]] })));
    vi.stubGlobal("fetch", fetchMock);
    const datasource = createQueryDatasource(RESULT_ID, firstBlock, vi.fn(), vi.fn());
    const filters: Record<string, StringFilterModel> = { status: { kind: "values", values: ["active"] } };

    expect(await load(datasource, 0, 50, [], filters)).toEqual({ rows: [{ c0: 2, c1: "active" }], lastRow: undefined });
    expect(fetchMock).toHaveBeenCalledWith("/api/example/query/rows", expect.objectContaining({
      body: JSON.stringify({ result_id: RESULT_ID, start_row: 0, end_row: 50, sorts: [], filters }),
    }));
  });

  it("shares the current grid state for another result view", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(firstBlock))));
    const onGridStateChange = vi.fn();
    const datasource = createQueryDatasource(RESULT_ID, firstBlock, vi.fn(), vi.fn(), undefined, onGridStateChange);
    const sorts = [{ colId: "total", sort: "desc" as const }];
    const filters: Record<string, StringFilterModel> = { status: { kind: "values", values: ["active"] } };

    await load(datasource, 0, 50, sorts, filters);
    expect(onGridStateChange).toHaveBeenCalledWith({
      sorts: [{ column: "total", direction: "desc" }], filters,
    });
    filters.status = { kind: "values", values: ["pending"] };
    expect(onGridStateChange.mock.calls[0][0].filters.status).toEqual({ kind: "values", values: ["active"] });
  });

  it("discards a late page from an older sort", async () => {
    let finishOld: (response: Response) => void = () => { throw new Error("Old request was not started"); };
    const fetchMock = vi.fn((_url: string, init: RequestInit) => {
      const request = JSON.parse(String(init.body)) as QueryRowsRequest;
      if (request.sorts[0]?.column === "total") {
        return new Promise<Response>((resolve) => { finishOld = resolve; });
      }
      return Promise.resolve(new Response(JSON.stringify({ ...firstBlock, rows: [[9, "active"]] })));
    });
    vi.stubGlobal("fetch", fetchMock);
    const onError = vi.fn();
    const onLoading = vi.fn();
    const datasource = createQueryDatasource(RESULT_ID, firstBlock, onError, onLoading);

    const oldPage = load(datasource, 0, 50, [{ colId: "total", sort: "asc" }]);
    const currentPage = load(datasource, 0, 50, [{ colId: "status", sort: "desc" }]);
    finishOld(new Response(JSON.stringify(firstBlock)));

    await expect(oldPage).rejects.toThrow("Grid request failed");
    expect(await currentPage).toEqual({ rows: [{ c0: 9, c1: "active" }], lastRow: undefined });
    expect(onError).toHaveBeenLastCalledWith(null);
    await vi.waitFor(() => expect(onLoading).toHaveBeenLastCalledWith(false));
  });

  it("discards a late page from an older filter", async () => {
    let finishOld: (response: Response) => void = () => { throw new Error("Old request was not started"); };
    const fetchMock = vi.fn((_url: string, init: RequestInit) => {
      const request = JSON.parse(String(init.body)) as QueryRowsRequest;
      if (request.filters.status?.kind === "text" && request.filters.status.value === "old") {
        return new Promise<Response>((resolve) => { finishOld = resolve; });
      }
      return Promise.resolve(new Response(JSON.stringify({ ...firstBlock, rows: [[2, "active"]] })));
    });
    vi.stubGlobal("fetch", fetchMock);
    const datasource = createQueryDatasource(RESULT_ID, firstBlock, vi.fn(), vi.fn());
    const oldFilter: Record<string, StringFilterModel> = { status: { kind: "text", operator: "equals", value: "old" } };
    const newFilter: Record<string, StringFilterModel> = { status: { kind: "text", operator: "equals", value: "active" } };

    const oldPage = load(datasource, 0, 50, [], oldFilter);
    const currentPage = load(datasource, 0, 50, [], newFilter);
    finishOld(new Response(JSON.stringify(firstBlock)));

    await expect(oldPage).rejects.toThrow("Grid request failed");
    expect(await currentPage).toEqual({ rows: [{ c0: 2, c1: "active" }], lastRow: undefined });
  });

  it("rejects a later page whose same-width schema changed", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      ...firstBlock,
      columns: [{ name: "status", data_type: "VARCHAR" }, { name: "total", data_type: "BIGINT" }],
      rows: [["active", 9]],
      start_row: 50,
    })));
    vi.stubGlobal("fetch", fetchMock);
    const onError = vi.fn();
    const datasource = createQueryDatasource(RESULT_ID, firstBlock, onError, vi.fn());

    await expect(load(datasource, 50, 100)).rejects.toThrow("Grid request failed");
    expect(onError).toHaveBeenLastCalledWith("The SQL result changed while loading rows. Run the query again.");
  });

  it("tells the user to rerun an expired result", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ detail: "expired" }), { status: 410 }));
    vi.stubGlobal("fetch", fetchMock);
    const onError = vi.fn();
    const datasource = createQueryDatasource(RESULT_ID, firstBlock, onError, vi.fn());

    await expect(load(datasource, 0, 50, [{ colId: "total", sort: "asc" }])).rejects.toThrow("Grid request failed");
    expect(onError).toHaveBeenLastCalledWith(EXPIRED_RESULT_MESSAGE);
    await expect(load(datasource, 0, 50)).rejects.toThrow("Grid request failed");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(onError).toHaveBeenLastCalledWith(EXPIRED_RESULT_MESSAGE);
  });
});

function load(
  datasource: ReturnType<typeof createQueryDatasource>,
  startRow: number,
  endRow: number,
  sortModel: IGetRowsParams<QueryRow>["sortModel"] = [],
  filterModel: Record<string, StringFilterModel> = {},
) {
  return new Promise<{ rows: QueryRow[]; lastRow: number | undefined }>((resolve, reject) => {
    const params: IGetRowsParams<QueryRow> = {
      startRow,
      endRow,
      sortModel,
      filterModel,
      api: {} as GridApi<QueryRow>,
      context: {},
      successCallback(rows, lastRow) { resolve({ rows, lastRow }); },
      failCallback() { reject(new Error("Grid request failed")); },
    };
    datasource.getRows(params);
  });
}
