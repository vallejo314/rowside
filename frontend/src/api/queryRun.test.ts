import { afterEach, expect, it, vi } from "vitest";
import { demoApi } from "./demoApi";
import { createHostedApi } from "./hostedApi";
import { createDatabaseApi } from "./databaseApi";
import type { ResultViewState } from "./types";

afterEach(() => vi.unstubAllGlobals());

it.each([
  { name: "demo", api: demoApi, prefix: "/api/example", headers: {} },
  {
    name: "hosted",
    api: createHostedApi("session-token"),
    prefix: "/api/viewer",
    headers: { Authorization: "Bearer session-token" },
  },
])("sends the selected workbook and grid state with a cancellable $name query", async ({ api, prefix, headers }) => {
  const fetcher = vi.fn(async () => new Response("{}"));
  vi.stubGlobal("fetch", fetcher);
  const controller = new AbortController();
  const state: ResultViewState = {
    sorts: [{ column: "Total", direction: "desc" }],
    filters: { Status: { kind: "values", values: ["Open", null] } },
  };

  await api.fetchRun({ sql: "SELECT * FROM data", datasetId: "selected-sheet", state }, controller.signal);

  expect(fetcher).toHaveBeenCalledExactlyOnceWith(`${prefix}/query/run`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    signal: controller.signal,
    body: JSON.stringify({
      sql: "SELECT * FROM data",
      start_row: 0,
      end_row: 50,
      sorts: state.sorts,
      filters: state.filters,
      dataset_id: "selected-sheet",
    }),
  });
});

it("uses default grid state and forwards cancellation for a database query", async () => {
  const fetcher = vi.fn(async () => new Response("{}"));
  vi.stubGlobal("fetch", fetcher);
  const controller = new AbortController();

  await createDatabaseApi("session-token", "orders-db").fetchRun({ sql: "SELECT 1" }, controller.signal);

  expect(fetcher).toHaveBeenCalledExactlyOnceWith("/api/viewer/database/query/run", {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: "Bearer session-token" },
    signal: controller.signal,
    body: JSON.stringify({
      resource_id: "orders-db",
      sql: "SELECT 1",
      start_row: 0,
      end_row: 50,
      sorts: [],
      filters: {},
    }),
  });
});
