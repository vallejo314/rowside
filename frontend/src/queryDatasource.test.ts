import type { GridApi, IGetRowsParams } from "ag-grid-community";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createQueryDatasource, type QueryRow, type QueryRowBlock } from "./queryDatasource";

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
      body: JSON.stringify({ sql: "SELECT * FROM data", start_row: 50, end_row: 100 }),
    }));
    expect(onError).toHaveBeenCalledWith(null);
    await vi.waitFor(() => expect(onLoading).toHaveBeenLastCalledWith(false));
  });
});

function load(datasource: ReturnType<typeof createQueryDatasource>, startRow: number, endRow: number) {
  return new Promise<{ rows: QueryRow[]; lastRow: number | undefined }>((resolve, reject) => {
    const params: IGetRowsParams<QueryRow> = {
      startRow,
      endRow,
      sortModel: [],
      filterModel: {},
      api: {} as GridApi<QueryRow>,
      context: {},
      successCallback(rows, lastRow) { resolve({ rows, lastRow }); },
      failCallback() { reject(new Error("Grid request failed")); },
    };
    datasource.getRows(params);
  });
}
