import type { GridApi, IDatasource, IGetRowsParams, SortModelItem } from "ag-grid-community";
import { describe, expect, it, vi } from "vitest";
import { createApiDatasource, type RequestRows } from "./apiDatasource";
import type { OrderRow } from "./orderTypes";
import type { StringFilterModel } from "./filterTypes";

type ApiBlock = Awaited<ReturnType<RequestRows>>;
type Completion =
  | { kind: "success"; rows: OrderRow[]; lastRow: number | undefined }
  | { kind: "failed" };

type GridRequest = {
  startRow: number;
  endRow: number;
  sortModel: SortModelItem[];
  filterModel: Record<string, StringFilterModel>;
};

describe("API datasource", () => {
  it("sends range, sort, and filters and decodes positional cells", async () => {
    const requests: Parameters<RequestRows>[0][] = [];
    const onError = vi.fn();
    const onLoading = vi.fn();
    const datasource = createApiDatasource({
      onError,
      onLoading,
      requestRows: async (request) => {
        requests.push(request);
        return _block(50, [51], true);
      },
    });
    const filters: GridRequest["filterModel"] = { status: { kind: "values", values: ["active", null] } };

    const result = await _load(datasource, {
      startRow: 50,
      endRow: 100,
      sortModel: [
        { colId: "createdAt", sort: "desc" },
        { colId: "status", sort: "asc" },
      ],
      filterModel: filters,
    });

    expect(requests).toEqual([{
      start_row: 50,
      end_row: 100,
      sorts: [
        { column: "created_at", direction: "desc" },
        { column: "status", direction: "asc" },
      ],
      filters,
    }]);
    expect(result).toEqual({
      kind: "success",
      rows: [{ id: 51, status: "active", amount: "382.25", createdAt: "2026-10-01 14:30", note: "Order 51" }],
      lastRow: 51,
    });
    expect(onError).toHaveBeenCalledWith(null);
    expect(onLoading.mock.calls).toEqual([[true], [false]]);
  });

  it("leaves the final row unknown while more blocks remain", async () => {
    const datasource = createApiDatasource({
      onError: () => {},
      onLoading: () => {},
      requestRows: async () => _block(0, [1, 2], false),
    });
    const result = await _load(datasource, { startRow: 0, endRow: 50, sortModel: [], filterModel: {} });
    expect(result.kind).toBe("success");
    if (result.kind === "success") {
      expect(result.lastRow).toBeUndefined();
    }
  });

  it("keeps an unsafe integer ID as its exact decimal string", async () => {
    const datasource = createApiDatasource({
      onError: () => {},
      onLoading: () => {},
      requestRows: async () => _block(0, ["9007199254740993"], true),
    });
    const result = await _load(datasource, { startRow: 0, endRow: 50, sortModel: [], filterModel: {} });
    expect(result.kind).toBe("success");
    if (result.kind === "success") {
      expect(result.rows[0]?.id).toBe("9007199254740993");
    }
  });

  it("rejects a late block from an older sort state", async () => {
    const resolvers: Array<(block: ApiBlock) => void> = [];
    const signals: AbortSignal[] = [];
    const datasource = createApiDatasource({
      onError: () => {},
      onLoading: () => {},
      requestRows: (_request, signal) => new Promise<ApiBlock>((resolve) => {
        signals.push(signal);
        resolvers.push(resolve);
      }),
    });
    const old = _load(datasource, { startRow: 0, endRow: 50, sortModel: [], filterModel: {} });
    const current = _load(datasource, {
      startRow: 0,
      endRow: 50,
      sortModel: [{ colId: "amount", sort: "desc" }],
      filterModel: {},
    });
    await Promise.resolve();
    expect(resolvers).toHaveLength(2);
    expect(signals[0]?.aborted).toBe(true);
    expect(signals[1]?.aborted).toBe(false);

    resolvers[0]?.(_block(0, [1], true));
    resolvers[1]?.(_block(0, [400], true));
    expect(await old).toEqual({ kind: "failed" });
    const result = await current;
    expect(result.kind).toBe("success");
    if (result.kind === "success") {
      expect(result.rows[0]?.id).toBe(400);
    }
  });

  it("keeps loading and a failed range visible while another block succeeds", async () => {
    const requests: Array<{
      resolve: (block: ApiBlock) => void;
      reject: (reason?: unknown) => void;
    }> = [];
    const onError = vi.fn();
    const onLoading = vi.fn();
    const datasource = createApiDatasource({
      onError,
      onLoading,
      requestRows: () => new Promise<ApiBlock>((resolve, reject) => requests.push({ resolve, reject })),
    });
    const first = _load(datasource, { startRow: 0, endRow: 50, sortModel: [], filterModel: {} });
    const second = _load(datasource, { startRow: 50, endRow: 100, sortModel: [], filterModel: {} });
    await Promise.resolve();
    expect(requests).toHaveLength(2);

    requests[0]?.reject(new Error("First block failed"));
    expect(await first).toEqual({ kind: "failed" });
    expect(onLoading.mock.calls).toEqual([[true]]);

    requests[1]?.resolve(_block(50, [51], false));
    expect((await second).kind).toBe("success");
    expect(onLoading.mock.calls).toEqual([[true], [false]]);
    expect(onError).toHaveBeenLastCalledWith("First block failed");

    const retry = _load(datasource, { startRow: 0, endRow: 50, sortModel: [], filterModel: {} });
    await Promise.resolve();
    requests[2]?.resolve(_block(0, [1], false));
    expect((await retry).kind).toBe("success");
    expect(onError).toHaveBeenLastCalledWith(null);
  });

  it("reports a failed row request", async () => {
    const onError = vi.fn();
    const onLoading = vi.fn();
    const datasource = createApiDatasource({
      onError,
      onLoading,
      requestRows: async () => { throw new Error("API unavailable"); },
    });
    const result = await _load(datasource, { startRow: 0, endRow: 50, sortModel: [], filterModel: {} });
    expect(result).toEqual({ kind: "failed" });
    expect(onError).toHaveBeenCalledWith("API unavailable");
    expect(onLoading.mock.calls).toEqual([[true], [false]]);
  });
});

/** Resolve when AG Grid's datasource calls its success or failure callback. */
function _load(datasource: IDatasource, request: GridRequest): Promise<Completion> {
  return new Promise((resolve) => {
    const params: IGetRowsParams<OrderRow> = {
      ...request,
      api: {} as GridApi<OrderRow>,
      context: {},
      successCallback(rows: OrderRow[], lastRow?: number) {
        resolve({ kind: "success", rows, lastRow });
      },
      failCallback() {
        resolve({ kind: "failed" });
      },
    };
    datasource.getRows(params);
  });
}

function _block(startRow: number, ids: Array<number | string>, endOfResult: boolean): ApiBlock {
  return {
    columns: [
      { name: "note", data_type: "VARCHAR" },
      { name: "id", data_type: "BIGINT" },
      { name: "created_at", data_type: "TIMESTAMP" },
      { name: "status", data_type: "VARCHAR" },
      { name: "amount", data_type: "DECIMAL(10,2)" },
    ],
    rows: ids.map((id) => [`Order ${id}`, id, "2026-10-01 14:30:00", "active", "382.25"]),
    start_row: startRow,
    end_of_result: endOfResult,
  };
}
