import { afterEach, expect, it, vi } from "vitest";
import { demoApi } from "./demoApi";
import { createHostedApi } from "./hostedApi";
import { createDatabaseApi } from "./databaseApi";
import type { ResultViewState } from "./types";
import { stubJsonResponse } from "./testFactories";

afterEach(() => vi.unstubAllGlobals());

it("requests the saved row's bounded page without changing the query context", async () => {
  const fetcher = stubJsonResponse({});
  const state: ResultViewState = { sorts: [{ column: "id", direction: "desc" }], filters: {} };
  await createHostedApi("session-token").fetchRun({ sql: "SELECT * FROM data", startRow: 900, state });
  expect(JSON.parse(fetcher.mock.calls[0][1]!.body as string)).toEqual({
    sql: "SELECT * FROM data",
    start_row: 900,
    end_row: 950,
    ...state,
  });
});

it.each([
  { name: "demo", api: demoApi, prefix: "/api/example", headers: {} },
  {
    name: "hosted",
    api: createHostedApi("session-token"),
    prefix: "/api/viewer",
    headers: { Authorization: "Bearer session-token" },
  },
])("sends the selected workbook and grid state with a cancellable $name query", async ({ api, prefix, headers }) => {
  const fetcher = stubJsonResponse({});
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
  const fetcher = stubJsonResponse({});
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

it.each([
  { name: "demo", api: demoApi, prefix: "/api/example" },
  { name: "hosted", api: createHostedApi("session-token"), prefix: "/api/viewer" },
])("omits the dataset and uses default grid state for a $name query", async ({ api, prefix }) => {
  const fetcher = stubJsonResponse({});

  await api.fetchRun({ sql: "SELECT 1" });

  expect(fetcher).toHaveBeenCalledOnce();
  const [url, init] = fetcher.mock.calls[0];
  expect(url).toBe(`${prefix}/query/run`);
  expect(JSON.parse(String(init?.body))).toEqual({
    sql: "SELECT 1",
    start_row: 0,
    end_row: 50,
    sorts: [],
    filters: {},
  });
});

it("preserves supplied database grid state without adding a file dataset", async () => {
  const fetcher = stubJsonResponse({});
  const state: ResultViewState = {
    sorts: [{ column: "Total", direction: "desc" }],
    filters: { Status: { kind: "values", values: ["Open", null] } },
  };

  await createDatabaseApi("session-token", "orders-db").fetchRun({ sql: "SELECT * FROM orders", state });

  expect(fetcher).toHaveBeenCalledOnce();
  expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toEqual({
    resource_id: "orders-db",
    sql: "SELECT * FROM orders",
    start_row: 0,
    end_row: 50,
    sorts: state.sorts,
    filters: state.filters,
  });
});
