import type { GridApi, IGetRowsParams } from "ag-grid-community";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { StringFilterModel } from "./filterTypes";
import { createQueryDatasource, type QueryRow, type QueryRowBlock, type QueryRowsRequest } from "./queryDatasource";

const firstBlock: QueryRowBlock = {
  columns: [{ name: "total", data_type: "BIGINT" }, { name: "status", data_type: "VARCHAR" }],
  rows: [[4, "active"]],
  start_row: 0,
  end_of_result: false,
};

describe("SQL datasource", () => {
  afterEach(() => vi.unstubAllGlobals());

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
    const datasource = createQueryDatasource("SELECT * FROM data", firstBlock, onError, onLoading);
    expect(await load(datasource, 0, 50)).toEqual({ rows: [{ c0: 4, c1: "active" }], lastRow: undefined });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(await load(datasource, 50, 100)).toEqual({ rows: [{ c0: 9, c1: null }], lastRow: 51 });
    expect(fetchMock).toHaveBeenCalledWith("/api/example/query/rows", expect.objectContaining({
      body: JSON.stringify({ sql: "SELECT * FROM data", start_row: 50, end_row: 100, sorts: [], filters: {} }),
    }));
    expect(onError).toHaveBeenCalledWith(null);
    await vi.waitFor(() => expect(onLoading).toHaveBeenLastCalledWith(false));
  });

  it("sends ordered sorts and fetches a new first page", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ...firstBlock, rows: [[9, "active"]] })));
    vi.stubGlobal("fetch", fetchMock);
    const datasource = createQueryDatasource("SELECT * FROM data", firstBlock, vi.fn(), vi.fn());
    const sorts = [{ colId: "status", sort: "asc" as const }, { colId: "total", sort: "desc" as const }];

    expect(await load(datasource, 0, 50, sorts)).toEqual({ rows: [{ c0: 9, c1: "active" }], lastRow: undefined });
    expect(fetchMock).toHaveBeenCalledWith("/api/example/query/rows", expect.objectContaining({
      body: JSON.stringify({
        sql: "SELECT * FROM data",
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
    const datasource = createQueryDatasource("SELECT * FROM data", firstBlock, vi.fn(), vi.fn());
    const filters: Record<string, StringFilterModel> = { status: { kind: "values", values: ["active"] } };

    expect(await load(datasource, 0, 50, [], filters)).toEqual({ rows: [{ c0: 2, c1: "active" }], lastRow: undefined });
    expect(fetchMock).toHaveBeenCalledWith("/api/example/query/rows", expect.objectContaining({
      body: JSON.stringify({ sql: "SELECT * FROM data", start_row: 0, end_row: 50, sorts: [], filters }),
    }));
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
    const datasource = createQueryDatasource("SELECT * FROM data", firstBlock, onError, onLoading);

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
    const datasource = createQueryDatasource("SELECT * FROM data", firstBlock, vi.fn(), vi.fn());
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
    const datasource = createQueryDatasource("SELECT * FROM data", firstBlock, onError, vi.fn());

    await expect(load(datasource, 50, 100)).rejects.toThrow("Grid request failed");
    expect(onError).toHaveBeenLastCalledWith("The SQL result changed while loading rows. Run the query again.");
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
