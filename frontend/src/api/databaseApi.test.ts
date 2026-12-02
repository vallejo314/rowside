import { afterEach, expect, it, vi } from "vitest";
import { createDatabaseApi } from "./databaseApi";
import { createDatabaseStateApi } from "./databaseStateApi";
import { ExpiredResultError } from "./responses";
import { stubJsonResponse } from "./testFactories";

afterEach(() => vi.unstubAllGlobals());

it("binds catalog, result reads, and exports to one selected resource and bearer", async () => {
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    expect(url).toContain("/api/viewer/database/");
    expect(init?.headers).toMatchObject({ Authorization: "Bearer private-token" });
    return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fetcher);
  const api = createDatabaseApi("private-token", "demo-analytics");
  const grid = { sorts: [{ column: "status", direction: "asc" as const }], filters: {} };
  const page = { result_id: "result-1", start_row: 0, end_row: 50, ...grid };
  await api.fetchCatalog();
  await api.fetchRun({ sql: "SELECT 1", state: grid });
  await api.fetchRows(page);
  await api.fetchJson(page);
  await api.fetchValues({ resultId: "result-1", column: "status" });
  await api.fetchExport({ format: "csv", resultId: "result-1", state: grid });

  expect(fetcher.mock.calls.map(([url]) => url)).toEqual([
    "/api/viewer/database/demo-analytics/catalog",
    "/api/viewer/database/query/run",
    "/api/viewer/database/query/rows",
    "/api/viewer/database/query/json",
    "/api/viewer/database/query/values",
    "/api/viewer/database/query/export/csv",
  ]);
  for (const [, init] of fetcher.mock.calls) {
    expect(init?.headers).toMatchObject({ Authorization: "Bearer private-token" });
    if (init?.body) expect(JSON.parse(String(init.body))).toMatchObject({ resource_id: "demo-analytics" });
  }
  expect(JSON.parse(String(fetcher.mock.calls[1][1]?.body))).toMatchObject({ sql: "SELECT 1", ...grid });
});

it("shows a structured PostgreSQL validation message", async () => {
  stubJsonResponse({ detail: { code: "invalid_sql", message: "Only one SELECT is allowed" } }, { status: 422 });
  await expect(
    createDatabaseApi("private-token", "demo-analytics").fetchRun({ sql: "DELETE FROM demo.orders" }),
  ).rejects.toThrow("Only one SELECT is allowed");
});

it.each([401, 404, 503])("reports database access failures with HTTP status %s", async (status) => {
  stubJsonResponse({ detail: "Database resource is unavailable" }, { status });
  const onAccess = vi.fn();
  const api = createDatabaseApi("token", "warehouse", onAccess);
  await expect(api.fetchCatalog()).rejects.toMatchObject({ status });
  await expect(
    api.fetchRows({ result_id: "result", start_row: 0, end_row: 1, sorts: [], filters: {} }),
  ).rejects.toMatchObject({ status });
  expect(onAccess.mock.calls).toEqual(status === 503 ? [] : [[status], [status]]);
});

it("keeps a missing saved view separate from lost database access", async () => {
  const onAccess = vi.fn();
  const state = createDatabaseStateApi("token", "warehouse", onAccess);
  stubJsonResponse({ detail: "This shared view was deleted" }, { status: 404 });
  await expect(state.getShared("view-id")).rejects.toMatchObject({ status: 404 });
  expect(onAccess).not.toHaveBeenCalled();
  stubJsonResponse({ detail: "Invalid or expired viewer session" }, { status: 401 });
  await expect(state.load()).rejects.toMatchObject({ status: 401 });
  expect(onAccess).toHaveBeenCalledExactlyOnceWith(401);
});

it("reports the expired snapshot ID from result operations and ignores aborted requests", async () => {
  stubJsonResponse({ detail: { code: "expired_result" } }, { status: 410 });
  const onExpiry = vi.fn();
  const api = createDatabaseApi("token", "warehouse", undefined, onExpiry);
  const grid = { sorts: [], filters: {} };
  const controller = new AbortController();
  controller.abort();
  await expect(
    api.fetchRows({ result_id: "aborted", start_row: 0, end_row: 1, ...grid }, controller.signal),
  ).rejects.toBeInstanceOf(ExpiredResultError);
  await expect(api.fetchJson({ result_id: "json", start_row: 0, end_row: 1, ...grid })).rejects.toBeInstanceOf(
    ExpiredResultError,
  );
  await expect(api.fetchValues({ resultId: "values", column: "id" })).rejects.toBeInstanceOf(ExpiredResultError);
  await expect(api.fetchExport({ resultId: "export", format: "csv", state: grid })).rejects.toBeInstanceOf(
    ExpiredResultError,
  );
  expect(onExpiry.mock.calls).toEqual([["json"], ["values"], ["export"]]);
});

it("shows the database row limit when a query cannot be exported", async () => {
  const message = "Query returns more than 10,000 rows. Add WHERE or LIMIT to run and export a smaller result.";
  stubJsonResponse({ detail: { code: "result_too_large", message } }, { status: 413 });
  await expect(
    createDatabaseApi("private-token", "demo-analytics").fetchRun({ sql: "SELECT * FROM demo.orders" }),
  ).rejects.toThrow(message);
});
