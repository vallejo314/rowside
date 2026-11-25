import { type GridApi, type IGetRowsParams } from "ag-grid-community";
import { afterEach, describe, expect, it, vi } from "vitest";
import { type StringFilterModel } from "../api/types";
import { createQueryDatasource } from "./queryDatasource";
import { EXPIRED_RESULT_MESSAGE, ExpiredResultError } from "../api/responses";
import { type QueryRow, type QueryRowBlock, type QueryRowsRequest } from "../api/types";

const RESULT_ID = "a".repeat(32);

const firstBlock: QueryRowBlock = {
  columns: [
    { name: "total", data_type: "BIGINT" },
    { name: "status", data_type: "VARCHAR" },
  ],
  rows: Array.from({ length: 50 }, () => [4, "active"]),
  start_row: 0,
  end_of_result: false,
};

describe("SQL datasource", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reuses a preflighted nonzero page and applies its terminal count only to the same grid context", async () => {
    const cached = {
      ...firstBlock,
      start_row: 50,
      rows: Array.from({ length: 10 }, () => [4, "active"]),
      end_of_result: true,
    };
    const fetchRows = vi.fn(async (request: QueryRowsRequest) => ({ ...firstBlock, start_row: request.start_row }));
    const datasource = createQueryDatasource({
      resultId: RESULT_ID,
      firstBlock: cached,
      onError: vi.fn(),
      onLoading: vi.fn(),
      fetchRows,
    });
    expect((await _load(datasource, 0, 50)).lastRow).toBe(60);
    expect((await _load(datasource, 50, 100)).lastRow).toBe(60);
    expect(fetchRows).toHaveBeenCalledOnce();
    const changed = await _load(datasource, 0, 50, [], { status: { kind: "values", values: ["other"] } });
    expect(changed.lastRow).toBeUndefined();
    expect(fetchRows).toHaveBeenCalledTimes(2);
    datasource.destroy!();
  });

  it("fails an in-flight read only once when it is destroyed", async () => {
    const reply = _deferred<QueryRowBlock>();
    const fetchRows = vi.fn(() => reply.promise);
    const onError = vi.fn(),
      onLoading = vi.fn();
    const datasource = createQueryDatasource({ resultId: RESULT_ID, firstBlock, onError, onLoading, fetchRows });
    const params: IGetRowsParams<QueryRow> = {
      startRow: 50,
      endRow: 100,
      sortModel: [],
      filterModel: {},
      api: {} as GridApi<QueryRow>,
      context: {},
      successCallback: vi.fn(),
      failCallback: vi.fn(),
    };
    datasource.getRows(params);
    await Promise.resolve();
    datasource.destroy!();
    expect(params.failCallback).toHaveBeenCalledOnce();
    const errors = onError.mock.calls.length,
      loading = onLoading.mock.calls.length;
    reply.resolve({ ...firstBlock, start_row: 50 });
    await reply.promise;
    await Promise.resolve();
    expect(params.successCallback).not.toHaveBeenCalled();
    expect(params.failCallback).toHaveBeenCalledOnce();
    expect(onError).toHaveBeenCalledTimes(errors);
    expect(onLoading).toHaveBeenCalledTimes(loading);
  });

  it("reports malformed outer JSON without reflecting response text", async () => {
    const onError = vi.fn();
    const fetchRows = vi.fn().mockRejectedValue(new SyntaxError("private-sentinel"));
    const datasource = createQueryDatasource({
      resultId: RESULT_ID,
      firstBlock,
      onError,
      onLoading: vi.fn(),
      fetchRows,
    });
    await expect(_load(datasource, 50, 100)).rejects.toThrow();
    expect(onError).toHaveBeenLastCalledWith("The server returned an invalid row page. Try again.");
  });

  it("retains result-wide expiry even when an older filter reports it", async () => {
    const old = _deferred<QueryRowBlock>(),
      latest = _deferred<QueryRowBlock>();
    const fetchRows = vi.fn().mockReturnValueOnce(old.promise).mockReturnValueOnce(latest.promise);
    const onError = vi.fn();
    const datasource = createQueryDatasource({
      resultId: RESULT_ID,
      firstBlock,
      onError,
      onLoading: vi.fn(),
      fetchRows,
    });
    const oldPage = _load(datasource, 50, 100).catch(() => undefined);
    await Promise.resolve();
    const currentPage = _load(datasource, 50, 100, [{ colId: "status", sort: "asc" }]).catch(() => undefined);
    await Promise.resolve();
    old.reject(new ExpiredResultError(EXPIRED_RESULT_MESSAGE));
    await currentPage;
    await oldPage;
    expect(onError).toHaveBeenLastCalledWith(EXPIRED_RESULT_MESSAGE);
    expect((fetchRows.mock.calls[1][1] as AbortSignal).aborted).toBe(true);
    latest.resolve({ ...firstBlock, start_row: 50 });
    await latest.promise;
    await expect(_load(datasource, 50, 100)).rejects.toThrow();
    expect(fetchRows).toHaveBeenCalledTimes(2);
  });

  it("retries an invalid cached first block through the adapter", async () => {
    const fetchRows = vi.fn(async () => ({ ...firstBlock, rows: [[9, "active"]], end_of_result: true }));
    const datasource = createQueryDatasource({
      resultId: RESULT_ID,
      firstBlock: { ...firstBlock, rows: [[9, {}]] } as unknown as QueryRowBlock,
      onError: vi.fn(),
      onLoading: vi.fn(),
      fetchRows,
    });
    await expect(_load(datasource, 0, 50)).rejects.toThrow("Grid request failed");
    expect(fetchRows).not.toHaveBeenCalled();
    expect(await _load(datasource, 0, 50)).toEqual({ rows: [{ c0: 9, c1: "active" }], lastRow: 1 });
    expect(fetchRows).toHaveBeenCalledOnce();
  });

  it("stops queued adapters and settles callbacks when destroyed", async () => {
    const fetchRows = vi.fn();
    const onLoading = vi.fn();
    const datasource = createQueryDatasource({
      resultId: RESULT_ID,
      firstBlock,
      onError: vi.fn(),
      onLoading,
      fetchRows,
    });
    const pending = _load(datasource, 50, 100).catch(() => undefined);
    datasource.destroy!();
    await pending;
    await Promise.resolve();
    expect(fetchRows).not.toHaveBeenCalled();
  });

  it("owns filter input before invoking a deferred adapter", async () => {
    const filter: StringFilterModel = { kind: "values", values: ["active"] };
    const filters = { status: filter };
    const fetchRows = vi.fn(async () => ({ ...firstBlock, start_row: 50 }));
    const datasource = createQueryDatasource({
      resultId: RESULT_ID,
      firstBlock,
      onError: vi.fn(),
      onLoading: vi.fn(),
      fetchRows,
    });
    const pending = _load(datasource, 50, 100, [], filters);
    filter.values.push("caller");
    await pending;
    expect(fetchRows).toHaveBeenCalledWith(
      expect.objectContaining({ sorts: [], filters: { status: { kind: "values", values: ["active"] } } }),
      expect.any(AbortSignal),
    );
  });

  it("clears prior page errors for an explicit cache refresh without reviving a terminal result", async () => {
    const onError = vi.fn();
    const fetchRows = vi
      .fn()
      .mockRejectedValueOnce(new Error("page unavailable"))
      .mockRejectedValueOnce(new ExpiredResultError(EXPIRED_RESULT_MESSAGE));
    const datasource = createQueryDatasource({
      resultId: RESULT_ID,
      firstBlock,
      onError,
      onLoading: vi.fn(),
      fetchRows,
    });
    await expect(_load(datasource, 50, 100)).rejects.toThrow();
    datasource.resetErrors();
    expect(onError).toHaveBeenLastCalledWith(null);
    await expect(_load(datasource, 50, 100)).rejects.toThrow();
    datasource.resetErrors();
    expect(onError).toHaveBeenLastCalledWith(EXPIRED_RESULT_MESSAGE);
    await expect(_load(datasource, 50, 100)).rejects.toThrow();
    expect(fetchRows).toHaveBeenCalledTimes(2);
  });

  it("settles synchronous adapter failure and permits retry", async () => {
    const fetchRows = vi
      .fn()
      .mockImplementationOnce(() => {
        throw new Error("adapter failed");
      })
      .mockResolvedValueOnce({ ...firstBlock, rows: [[9, null]], start_row: 50, end_of_result: true });
    const onError = vi.fn(),
      onLoading = vi.fn();
    const datasource = createQueryDatasource({ resultId: RESULT_ID, firstBlock, onError, onLoading, fetchRows });
    await expect(_load(datasource, 50, 100)).rejects.toThrow("Grid request failed");
    await vi.waitFor(() => expect(onLoading).toHaveBeenLastCalledWith(false));
    expect(onError).toHaveBeenLastCalledWith("adapter failed");
    expect((await _load(datasource, 50, 100)).rows).toEqual([{ c0: 9, c1: null }]);
  });

  it.each([
    null,
    { ...firstBlock, start_row: 50, end_of_result: "false" },
    { ...firstBlock, start_row: 50, rows: [[9, {}]], end_of_result: true },
    { ...firstBlock, start_row: 50, rows: [[9, Number.POSITIVE_INFINITY]], end_of_result: true },
    { ...firstBlock, start_row: 50, rows: Array(51).fill([9, "active"]), end_of_result: true },
    { ...firstBlock, start_row: 50, rows: [[9, "active"]], end_of_result: false },
  ])("rejects malformed row pages without completing the grid block: %j", async (block) => {
    const onError = vi.fn(),
      onLoading = vi.fn();
    const fetchRows = vi.fn(async () => block as unknown as QueryRowBlock);
    const datasource = createQueryDatasource({ resultId: RESULT_ID, firstBlock, onError, onLoading, fetchRows });
    await expect(_load(datasource, 50, 100)).rejects.toThrow("Grid request failed");
    expect(onError).toHaveBeenLastCalledWith("The server returned an invalid row page. Try again.");
    await vi.waitFor(() => expect(onLoading).toHaveBeenLastCalledWith(false));
  });

  it("keeps a failed page visible when another page succeeds", async () => {
    const later = _deferred<QueryRowBlock>();
    const onError = vi.fn();
    const fetchRows = vi.fn().mockRejectedValueOnce(new Error("page unavailable")).mockReturnValueOnce(later.promise);
    const datasource = createQueryDatasource({
      resultId: RESULT_ID,
      firstBlock,
      onError,
      onLoading: vi.fn(),
      fetchRows,
    });
    const failed = _load(datasource, 50, 100).catch(() => undefined);
    const succeeding = _load(datasource, 100, 150);
    await failed;
    later.resolve({ ...firstBlock, rows: [[9, "active"]], start_row: 100, end_of_result: true });
    await succeeding;
    expect(onError).toHaveBeenLastCalledWith("page unavailable");
    fetchRows.mockResolvedValueOnce({ ...firstBlock, start_row: 50 });
    await _load(datasource, 50, 100);
    expect(onError).toHaveBeenLastCalledWith(null);
  });

  it("retires an older attempt when the same page is requested again", async () => {
    const old = _deferred<QueryRowBlock>();
    const onError = vi.fn();
    const fetchRows = vi
      .fn()
      .mockReturnValueOnce(old.promise)
      .mockResolvedValueOnce({ ...firstBlock, rows: [[9, "active"]], start_row: 50, end_of_result: true });
    const datasource = createQueryDatasource({
      resultId: RESULT_ID,
      firstBlock,
      onError,
      onLoading: vi.fn(),
      fetchRows,
    });
    const original = _load(datasource, 50, 100).catch(() => undefined);
    await Promise.resolve();
    const oldSignal = fetchRows.mock.calls[0][1] as AbortSignal;
    await _load(datasource, 50, 100);
    expect(oldSignal.aborted).toBe(true);
    old.reject(new Error("retired failure"));
    await original;
    expect(onError).toHaveBeenLastCalledWith(null);
  });

  it("does not retire equivalent filter objects with reordered fields", async () => {
    const first = _deferred<QueryRowBlock>();
    const fetchRows = vi
      .fn()
      .mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce({ ...firstBlock, rows: [[9, "active"]], start_row: 100, end_of_result: true });
    const datasource = createQueryDatasource({
      resultId: RESULT_ID,
      firstBlock,
      onError: vi.fn(),
      onLoading: vi.fn(),
      fetchRows,
    });
    const pending = _load(datasource, 50, 100, [], { status: { kind: "text", operator: "equals", value: "active" } });
    await Promise.resolve();
    const firstSignal = fetchRows.mock.calls[0][1] as AbortSignal;
    await _load(datasource, 100, 150, [], { status: { value: "active", operator: "equals", kind: "text" } });
    expect(firstSignal.aborted).toBe(false);
    first.resolve({ ...firstBlock, start_row: 50 });
    await pending;
  });

  it("reuses a restored first page only while its saved filters and sorts still match", async () => {
    const grid = {
      sorts: [{ column: "status", direction: "desc" as const }],
      filters: { status: { kind: "values" as const, values: ["active"] } },
    };
    const fetchRows = vi.fn(async () => ({ ...firstBlock, rows: [[8, "other"]], end_of_result: true }));
    const datasource = createQueryDatasource({
      resultId: RESULT_ID,
      firstBlock,
      onError: vi.fn(),
      onLoading: vi.fn(),
      fetchRows,
      firstBlockState: grid,
    });
    const restored = await _load(datasource, 0, 50, [{ colId: "status", sort: "desc" }], grid.filters);
    expect(restored.rows).toHaveLength(50);
    expect(restored.rows[0]).toEqual({ c0: 4, c1: "active" });
    expect(fetchRows).not.toHaveBeenCalled();
    expect((await _load(datasource, 0, 50)).rows).toEqual([{ c0: 8, c1: "other" }]);
    expect(fetchRows).toHaveBeenCalledOnce();
  });

  it("uses the Run response for the first page and maps later positional cells", async () => {
    const fetchMock = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            ...firstBlock,
            rows: [[9, null]],
            start_row: 50,
            end_of_result: true,
          }),
          { status: 200 },
        ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const onError = vi.fn();
    const onLoading = vi.fn();
    const datasource = createQueryDatasource({ resultId: RESULT_ID, firstBlock, onError, onLoading });
    const first = await _load(datasource, 0, 50);
    expect(first.rows).toHaveLength(50);
    expect(first.rows[0]).toEqual({ c0: 4, c1: "active" });
    expect(first.lastRow).toBeUndefined();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(await _load(datasource, 50, 100)).toEqual({ rows: [{ c0: 9, c1: null }], lastRow: 51 });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/example/query/rows",
      expect.objectContaining({
        body: JSON.stringify({ result_id: RESULT_ID, start_row: 50, end_row: 100, sorts: [], filters: {} }),
      }),
    );
    expect(onError).toHaveBeenCalledWith(null);
    await vi.waitFor(() => expect(onLoading).toHaveBeenLastCalledWith(false));
  });

  it("sends ordered sorts and fetches a new first page", async () => {
    const fetchMock = vi.fn(
      async () => new Response(JSON.stringify({ ...firstBlock, rows: [[9, "active"]], end_of_result: true })),
    );
    vi.stubGlobal("fetch", fetchMock);
    const datasource = createQueryDatasource({ resultId: RESULT_ID, firstBlock, onError: vi.fn(), onLoading: vi.fn() });
    const sorts = [
      { colId: "status", sort: "asc" as const },
      { colId: "total", sort: "desc" as const },
    ];

    expect(await _load(datasource, 0, 50, sorts)).toEqual({ rows: [{ c0: 9, c1: "active" }], lastRow: 1 });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/example/query/rows",
      expect.objectContaining({
        body: JSON.stringify({
          result_id: RESULT_ID,
          start_row: 0,
          end_row: 50,
          sorts: [
            { column: "status", direction: "asc" },
            { column: "total", direction: "desc" },
          ],
          filters: {},
        }),
      }),
    );
  });

  it("sends filters and refetches the first page instead of using the unfiltered Run response", async () => {
    const fetchMock = vi.fn(
      async () => new Response(JSON.stringify({ ...firstBlock, rows: [[2, "active"]], end_of_result: true })),
    );
    vi.stubGlobal("fetch", fetchMock);
    const datasource = createQueryDatasource({ resultId: RESULT_ID, firstBlock, onError: vi.fn(), onLoading: vi.fn() });
    const filters: Record<string, StringFilterModel> = { status: { kind: "values", values: ["active"] } };

    expect(await _load(datasource, 0, 50, [], filters)).toEqual({
      rows: [{ c0: 2, c1: "active" }],
      lastRow: 1,
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/example/query/rows",
      expect.objectContaining({
        body: JSON.stringify({ result_id: RESULT_ID, start_row: 0, end_row: 50, sorts: [], filters }),
      }),
    );
  });

  it("discards a late page from an older sort", async () => {
    let finishOld: (response: Response) => void = () => {
      throw new Error("Old request was not started");
    };
    const fetchMock = vi.fn((_url: string, init: RequestInit) => {
      const request = JSON.parse(String(init.body)) as QueryRowsRequest;
      if (request.sorts[0]?.column === "total") {
        return new Promise<Response>((resolve) => {
          finishOld = resolve;
        });
      }
      return Promise.resolve(
        new Response(JSON.stringify({ ...firstBlock, rows: [[9, "active"]], end_of_result: true })),
      );
    });
    vi.stubGlobal("fetch", fetchMock);
    const onError = vi.fn();
    const onLoading = vi.fn();
    const datasource = createQueryDatasource({ resultId: RESULT_ID, firstBlock, onError, onLoading });

    const oldPage = _load(datasource, 0, 50, [{ colId: "total", sort: "asc" }]);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    const currentPage = _load(datasource, 0, 50, [{ colId: "status", sort: "desc" }]);
    finishOld(new Response(JSON.stringify(firstBlock)));

    await expect(oldPage).rejects.toThrow("Grid request failed");
    expect(await currentPage).toEqual({ rows: [{ c0: 9, c1: "active" }], lastRow: 1 });
    expect(onError).toHaveBeenLastCalledWith(null);
    await vi.waitFor(() => expect(onLoading).toHaveBeenLastCalledWith(false));
  });

  it("discards a late page from an older filter", async () => {
    let finishOld: (response: Response) => void = () => {
      throw new Error("Old request was not started");
    };
    const fetchMock = vi.fn((_url: string, init: RequestInit) => {
      const request = JSON.parse(String(init.body)) as QueryRowsRequest;
      if (request.filters.status?.kind === "text" && request.filters.status.value === "old") {
        return new Promise<Response>((resolve) => {
          finishOld = resolve;
        });
      }
      return Promise.resolve(
        new Response(JSON.stringify({ ...firstBlock, rows: [[2, "active"]], end_of_result: true })),
      );
    });
    vi.stubGlobal("fetch", fetchMock);
    const datasource = createQueryDatasource({ resultId: RESULT_ID, firstBlock, onError: vi.fn(), onLoading: vi.fn() });
    const oldFilter: Record<string, StringFilterModel> = { status: { kind: "text", operator: "equals", value: "old" } };
    const newFilter: Record<string, StringFilterModel> = {
      status: { kind: "text", operator: "equals", value: "active" },
    };

    const oldPage = _load(datasource, 0, 50, [], oldFilter);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    const currentPage = _load(datasource, 0, 50, [], newFilter);
    finishOld(new Response(JSON.stringify(firstBlock)));

    await expect(oldPage).rejects.toThrow("Grid request failed");
    expect(await currentPage).toEqual({ rows: [{ c0: 2, c1: "active" }], lastRow: 1 });
  });

  it("rejects a later page whose same-width schema changed", async () => {
    const fetchMock = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            ...firstBlock,
            columns: [
              { name: "status", data_type: "VARCHAR" },
              { name: "total", data_type: "BIGINT" },
            ],
            rows: [["active", 9]],
            start_row: 50,
            end_of_result: true,
          }),
        ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const onError = vi.fn();
    const datasource = createQueryDatasource({ resultId: RESULT_ID, firstBlock, onError, onLoading: vi.fn() });

    await expect(_load(datasource, 50, 100)).rejects.toThrow("Grid request failed");
    expect(onError).toHaveBeenLastCalledWith("The SQL result changed while loading rows. Run the query again.");
    await expect(_load(datasource, 50, 100)).rejects.toThrow("Grid request failed");
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it("tells the user to rerun an expired result", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ detail: "expired" }), { status: 410 }));
    vi.stubGlobal("fetch", fetchMock);
    const onError = vi.fn();
    const datasource = createQueryDatasource({ resultId: RESULT_ID, firstBlock, onError, onLoading: vi.fn() });

    await expect(_load(datasource, 0, 50, [{ colId: "total", sort: "asc" }])).rejects.toThrow("Grid request failed");
    expect(onError).toHaveBeenLastCalledWith(EXPIRED_RESULT_MESSAGE);
    await expect(_load(datasource, 0, 50)).rejects.toThrow("Grid request failed");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(onError).toHaveBeenLastCalledWith(EXPIRED_RESULT_MESSAGE);
  });
});

function _deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((complete, fail) => {
    resolve = complete;
    reject = fail;
  });
  return { promise, resolve, reject };
}

function _load(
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
      successCallback(rows, lastRow) {
        resolve({ rows, lastRow });
      },
      failCallback() {
        reject(new Error("Grid request failed"));
      },
    };
    datasource.getRows(params);
  });
}
