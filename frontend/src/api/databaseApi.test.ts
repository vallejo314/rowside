import { afterEach, expect, it, vi } from "vitest";
import { createDatabaseApi } from "./databaseApi";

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
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify({ detail: { code: "invalid_sql", message: "Only one SELECT is allowed" } }), {
          status: 422,
          headers: { "Content-Type": "application/json" },
        }),
    ),
  );
  await expect(
    createDatabaseApi("private-token", "demo-analytics").fetchRun({ sql: "DELETE FROM demo.orders" }),
  ).rejects.toThrow("Only one SELECT is allowed");
});

it("shows the database row limit when a query cannot be exported", async () => {
  const message = "Query returns more than 10,000 rows. Add WHERE or LIMIT to run and export a smaller result.";
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify({ detail: { code: "result_too_large", message } }), {
          status: 413,
          headers: { "Content-Type": "application/json" },
        }),
    ),
  );
  await expect(
    createDatabaseApi("private-token", "demo-analytics").fetchRun({ sql: "SELECT * FROM demo.orders" }),
  ).rejects.toThrow(message);
});
