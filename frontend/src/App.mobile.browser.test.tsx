import { getGridApi } from "ag-grid-community";
import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, expect, inject, it, onTestFinished } from "vitest";
import { commands, page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { App } from "./App";
import { createHostedApi } from "./api/hostedApi";
import { queryRunResponseFactory } from "./api/testFactories";
import type { QueryRowsRequest, QueryRunBody, ResultViewState } from "./api/types";
import { baselineRoutes } from "../test-support/mobile/baselineFixtures";
import { mswFixtureHandlers } from "../test-support/mobile/mswFixtures";
import { mobileViewport } from "../test-support/mobile/viewport";
import { savedViewFactory } from "./viewer/testFactories";
import type { StoredViewerState } from "./viewer/types";
import { draftStorageKeys } from "./viewer/draftKeys";
import "@mantine/core/styles.css";
import "./styles.css";

const worker = setupWorker();

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
afterEach(() => worker.resetHandlers());
afterAll(() => worker.stop());

it("recovers the executed result and a newer draft when the same card receives a fresh launch", async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
  const routes = baselineRoutes("file", "dark", { fileShared: false });
  const state = routes.find((route) => route.path === "/api/viewer/state")!.body as StoredViewerState;
  const identity = {
    ...state,
    launch: {
      thread: { channel_id: "C-MOBILE", thread_ts: "1700000000.000001" },
      message: { channel_id: "C-MOBILE", message_ts: "1700000000.000001" },
      shared_view_id: null,
    },
  };
  const result = routes.find((route) => route.path === "/api/viewer/query/run")!.body;
  const executed = queryRunResponseFactory.build({ result_id: "9".repeat(32), block: { rows: [[73]] } });
  const runs: string[] = [];
  worker.use(
    http.get("/api/viewer/state", () => HttpResponse.json(identity)),
    http.post("/api/viewer/query/run", async ({ request }) => {
      const { sql } = (await request.json()) as QueryRunBody;
      runs.push(sql);
      return Response.json(sql === "SELECT * FROM data LIMIT 1" ? executed : result);
    }),
    ...mswFixtureHandlers(
      routes.filter((route) => !["/api/viewer/state", "/api/viewer/query/run"].includes(route.path)),
    ),
  );
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const firstRecovery = { reference: "e".repeat(64), expires_at };
  const nextRecovery = { reference: "f".repeat(64), expires_at: expires_at + 1 };
  onTestFinished(() => {
    localStorage.removeItem(draftStorageKeys(identity, firstRecovery.reference).key);
    localStorage.removeItem(draftStorageKeys(identity, nextRecovery.reference).key);
  });
  const first = await render(<App api={createHostedApi("synthetic-first-grant")} embedded recovery={firstRecovery} />);
  await expect.element(page.getByRole("columnheader", { name: /^id\b/ })).toBeVisible();
  const editor = page.getByRole("textbox", { name: "SQL query", exact: true });
  await commands.mobileTap(editor.selector);
  await userEvent.keyboard("{Control>}a{/Control}SELECT * FROM data LIMIT 1");
  await commands.mobileTap(page.getByRole("button", { name: "Run", exact: true }).selector);
  await expect.poll(() => runs).toEqual(["SELECT * FROM data", "SELECT * FROM data LIMIT 1"]);
  await expect.element(page.getByRole("gridcell", { name: "73", exact: true })).toBeVisible();
  await commands.mobileTap(editor.selector);
  await userEvent.keyboard("{Control>}a{/Control}SELECT status FROM data WHERE");
  await expect
    .poll(() => JSON.parse(localStorage.getItem(draftStorageKeys(identity, firstRecovery.reference).key)!)?.sql)
    .toBe("SELECT status FROM data WHERE");
  await first.unmount();
  const next = await render(<App api={createHostedApi("synthetic-fresh-grant")} embedded recovery={nextRecovery} />);
  try {
    await expect
      .element(page.getByRole("textbox", { name: "SQL query", exact: true }))
      .toHaveTextContent("SELECT status FROM data WHERE");
    await expect.element(page.getByRole("gridcell", { name: "73", exact: true })).toBeVisible();
    await expect.poll(() => runs.length).toBe(3);
    expect(runs[2]).toBe("SELECT * FROM data LIMIT 1");
  } finally {
    await next.unmount();
  }
});

it("restores the filtered and sorted first page plus column settings on a fresh launch", async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
  const routes = baselineRoutes("file", "dark", { fileShared: false });
  const state = routes.find((route) => route.path === "/api/viewer/state")!.body as StoredViewerState;
  const identity = {
    ...state,
    launch: {
      thread: { channel_id: "C-GRID", thread_ts: "1700000000.000001" },
      message: { channel_id: "C-GRID", message_ts: "1700000000.000001" },
      shared_view_id: null,
    },
  };
  const runs: QueryRunBody[] = [];
  const reads: QueryRowsRequest[] = [];
  worker.use(
    http.get("/api/viewer/state", () => HttpResponse.json(identity)),
    http.post("/api/viewer/query/run", async ({ request }) => {
      const body = (await request.json()) as QueryRunBody;
      runs.push(body);
      return HttpResponse.json({ result_id: "8".repeat(32), block: _gridRecoveryBlock(body) });
    }),
    http.post("/api/viewer/query/rows", async ({ request }) => {
      const body = (await request.json()) as QueryRowsRequest;
      reads.push(body);
      return HttpResponse.json(_gridRecoveryBlock(body));
    }),
    http.post("/api/viewer/query/values", () => HttpResponse.json({ kind: "values", values: ["active", "pending"] })),
    ...mswFixtureHandlers(
      routes.filter(
        (route) =>
          ![
            "/api/viewer/state",
            "/api/viewer/query/run",
            "/api/viewer/query/rows",
            "/api/viewer/query/values",
          ].includes(route.path),
      ),
    ),
  );
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const firstRecovery = { reference: "1".repeat(64), expires_at };
  const nextRecovery = { reference: "2".repeat(64), expires_at };
  const firstKey = draftStorageKeys(identity, firstRecovery.reference).key;
  onTestFinished(() => {
    localStorage.removeItem(firstKey);
    localStorage.removeItem(draftStorageKeys(identity, nextRecovery.reference).key);
  });
  const first = await render(<App api={createHostedApi("synthetic-grid-first")} embedded recovery={firstRecovery} />);
  await expect.element(page.getByRole("gridcell", { name: "active", exact: true })).toBeVisible();
  const filter = document.querySelector<HTMLElement>('.ag-header-cell[col-id="status"] .ag-header-cell-filter-button')!;
  await commands.mobileTap(page.elementLocator(filter).selector);
  await commands.mobileTap(page.getByRole("button", { name: "Choose Values", exact: true }).selector);
  await commands.mobileTap(page.getByRole("button", { name: 'Show only "pending" in status', exact: true }).selector);
  await userEvent.keyboard("{Escape}");
  await expect.poll(() => reads.at(-1)?.filters).toEqual({ status: { kind: "values", values: ["pending"] } });
  const idHeader = page.getByRole("columnheader", { name: /^id\b/ });
  await commands.mobileTap(idHeader.selector);
  await expect.poll(() => reads.at(-1)?.sorts).toEqual([{ column: "id", direction: "asc" }]);
  await commands.mobileTap(idHeader.selector);
  await expect.poll(() => reads.at(-1)?.sorts).toEqual([{ column: "id", direction: "desc" }]);
  const api = getGridApi(page.getByRole("grid", { name: "" }).element())!;
  api.applyColumnState({
    state: [
      { colId: "status", width: 180, flex: null, pinned: "left" },
      { colId: "id", width: 160, flex: null },
      { colId: "amount", hide: true },
    ],
    applyOrder: true,
  });
  await expect
    .poll(() => JSON.parse(localStorage.getItem(firstKey)!)?.result_settings.columns[0])
    .toMatchObject({
      column: "status",
      width: 180,
      flex: null,
      pinned: "left",
    });
  await first.unmount();
  const next = await render(<App api={createHostedApi("synthetic-grid-fresh")} embedded recovery={nextRecovery} />);
  try {
    await expect.poll(() => runs.length).toBe(2);
    expect(runs[1]).toMatchObject({
      sorts: [{ column: "id", direction: "desc" }],
      filters: { status: { kind: "values", values: ["pending"] } },
    });
    await expect.element(page.getByRole("gridcell", { name: "3", exact: true })).toBeVisible();
    const restored = getGridApi(page.getByRole("grid", { name: "" }).element())!;
    expect(restored.getFilterModel()).toEqual({ status: { kind: "values", values: ["pending"] } });
    expect(restored.getColumnState()).toEqual([
      expect.objectContaining({ colId: "status", width: 180, flex: null, pinned: "left" }),
      expect.objectContaining({ colId: "id", width: 160, flex: null, sort: "desc" }),
      expect.objectContaining({ colId: "amount", hide: true }),
    ]);
    await expect.poll(() => restored.getDisplayedRowAtIndex(0)?.data?.c0).toBe(3);
    expect(reads).toHaveLength(3);
  } finally {
    await next.unmount();
  }
});

it("preserves a newer saved-view choice when source metadata arrives late", async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
  const recovery = { reference: "d".repeat(64), expires_at: Math.floor(Date.now() / 1000) + 600 };
  const routes = baselineRoutes("file", "dark", { fileShared: false });
  const state = routes.find((route) => route.path === "/api/viewer/state")!.body as StoredViewerState;
  const key = draftStorageKeys(state, recovery.reference).key;
  localStorage.setItem(
    key,
    JSON.stringify({ sql: "SELECT stale_draft FROM data WHERE", expires_at: recovery.expires_at }),
  );
  const view = savedViewFactory.build({
    id: "a".repeat(32),
    name: "New Selection",
    definition: { source: { file_id: "F-MOBILE" }, sql: "SELECT status FROM data" },
  });
  const source = routes.find((route) => route.path === "/api/viewer/source")!.body;
  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  onTestFinished(() => {
    release();
    localStorage.removeItem(key);
  });
  worker.use(
    http.get("/api/viewer/source", async () => {
      await pending;
      return Response.json(source);
    }),
    http.get("/api/viewer/state", () => HttpResponse.json({ ...state, views: [view] })),
    http.post("/api/viewer/query/apply", () =>
      HttpResponse.json({
        ...queryRunResponseFactory.build({
          block: { columns: [{ name: "status", data_type: "VARCHAR" }], rows: [["active"]] },
        }),
        dataset: null,
      }),
    ),
    ...mswFixtureHandlers(
      routes.filter(
        (route) => !["/api/viewer/source", "/api/viewer/state", "/api/viewer/query/apply"].includes(route.path),
      ),
    ),
  );
  const ui = await render(<App api={createHostedApi("synthetic-late-source")} embedded recovery={recovery} />);
  try {
    await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
    const views = page.getByRole("combobox", { name: "Saved Views", exact: true });
    await expect.element(views).toBeEnabled();
    await userEvent.selectOptions(views, `private:${view.id}`);
    await expect.element(views).toHaveValue(`private:${view.id}`);
    await commands.mobileTap(page.getByRole("button", { name: "Close Controls", exact: true }).selector);
    release();
    await expect
      .element(page.getByRole("textbox", { name: "SQL query", exact: true }))
      .toHaveTextContent(view.definition.sql);
    await expect.poll(() => JSON.parse(localStorage.getItem(key) ?? "null")?.sql).toBe(view.definition.sql);
  } finally {
    release();
    await ui.unmount();
  }
});

it("restores a file draft after remount without running the unfinished SQL", async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
  const recovery = { reference: "c".repeat(64), expires_at: Math.floor(Date.now() / 1000) + 600 };
  const routes = baselineRoutes("file", "dark", { fileShared: false });
  const state = routes.find((route) => route.path === "/api/viewer/state")!.body as StoredViewerState;
  const key = draftStorageKeys(state, recovery.reference).key;
  onTestFinished(() => localStorage.removeItem(key));
  const runs: string[] = [];
  const result = routes.find((route) => route.path === "/api/viewer/query/run")!.body;
  worker.use(
    http.post("/api/viewer/query/run", async ({ request }) => {
      runs.push(((await request.json()) as QueryRunBody).sql);
      return Response.json(result);
    }),
    ...mswFixtureHandlers(routes.filter((route) => route.path !== "/api/viewer/query/run")),
  );
  const api = createHostedApi("synthetic-draft-session");
  const first = await render(<App api={api} embedded recovery={recovery} />);
  await expect.element(page.getByRole("columnheader", { name: /^id\b/ })).toBeVisible();
  const editor = page.getByRole("textbox", { name: "SQL query", exact: true });
  await commands.mobileTap(editor.selector);
  await userEvent.keyboard("{Control>}a{/Control}SELECT status FROM data WHERE");
  await expect.poll(() => JSON.parse(localStorage.getItem(key) ?? "null")?.sql).toBe("SELECT status FROM data WHERE");
  await first.unmount();
  const second = await render(<App api={api} embedded recovery={recovery} />);
  try {
    await expect
      .element(page.getByRole("textbox", { name: "SQL query", exact: true }))
      .toHaveTextContent("SELECT status FROM data WHERE");
    await expect.element(page.getByRole("columnheader", { name: /^id\b/ })).toBeVisible();
    expect(runs).toEqual(["SELECT * FROM data", "SELECT * FROM data"]);
  } finally {
    await second.unmount();
  }
});

it("wraps a long source error and keeps Retry Source reachable in short viewports", async () => {
  let attempts = 0;
  worker.use(
    http.get("/api/viewer/source", () => {
      attempts++;
      return HttpResponse.json({ detail: `Fixture source is unavailable: ${"x".repeat(350)}` }, { status: 503 });
    }),
    ...mswFixtureHandlers(baselineRoutes("file", "light", { fileShared: false })),
  );
  await render(<App api={createHostedApi("synthetic-source-error")} />);
  await expect.element(page.getByRole("alert")).toBeVisible();
  for (const size of [
    { width: 320, height: 568 },
    { width: 900, height: 375 },
  ]) {
    await mobileViewport(size.width, size.height);
    const main = document.querySelector<HTMLElement>("main.viewer")!;
    expect(main.scrollWidth).toBeLessThanOrEqual(main.clientWidth);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(innerWidth);
    const retry = page.getByRole("button", { name: "Retry Source", exact: true });
    const before = attempts;
    await commands.mobileTap(retry.selector);
    await expect.poll(() => attempts).toBe(before + 1);
    await expect.element(page.getByRole("alert")).toBeVisible();
    const rect = retry.element().getBoundingClientRect();
    expect(rect.top).toBeGreaterThanOrEqual(0);
    expect(rect.bottom).toBeLessThanOrEqual(innerHeight);
  }
});

it("retains the newer SQL draft and editing focus when a pending Run completes after reflow", async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
  const first = queryRunResponseFactory.build({ result_id: "7".repeat(32) });
  const next = queryRunResponseFactory.build({ result_id: "8".repeat(32), block: { rows: [[2]] } });
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => {
    finish = resolve;
  });
  const runs: QueryRunBody[] = [];
  worker.use(
    http.get("/api/viewer/schema", () => HttpResponse.json({ columns: first.block.columns })),
    http.post("/api/viewer/query/run", async ({ request }) => {
      runs.push((await request.json()) as QueryRunBody);
      if (runs.length === 1) return HttpResponse.json(first);
      await pending;
      return HttpResponse.json(next);
    }),
    ...mswFixtureHandlers(
      baselineRoutes("file", "light", { fileShared: false }).filter((route) =>
        ["/api/viewer/source", "/api/viewer/state"].includes(route.path),
      ),
    ),
  );
  try {
    await render(<App api={createHostedApi("synthetic-pending-run")} />);
    await expect.element(page.getByRole("gridcell", { name: "1", exact: true })).toBeVisible();
    const editor = page.getByRole("textbox", { name: "SQL query", exact: true });
    const grid = page.getByRole("grid", { name: "" }).element();
    await commands.mobileTap(editor.selector);
    await userEvent.keyboard("{Control>}a{/Control}SELECT 2 AS id LIMIT 1");
    await commands.mobileTap(page.getByRole("button", { name: "Run", exact: true }).selector);
    await expect.poll(() => runs.length).toBe(2);
    await commands.mobileTap(editor.selector);
    await userEvent.keyboard("{Control>}a{/Control}SELECT 3 AS id LIMIT 1");
    await expect.element(editor).toHaveTextContent("SELECT 3 AS id LIMIT 1");
    const input = editor.element();
    await mobileViewport(900, 375);
    expect(editor.element()).toBe(input);
    await expect.element(editor).toHaveFocus();
    expect(page.getByRole("grid", { name: "" }).element()).toBe(grid);
    await expect.element(page.getByRole("gridcell", { name: "1", exact: true })).toBeVisible();
    finish();
    await expect.element(page.getByRole("gridcell", { name: "2", exact: true })).toBeVisible();
    await expect.element(editor).toHaveTextContent("SELECT 3 AS id LIMIT 1");
    await expect.element(editor).toHaveFocus();
    expect(runs).toHaveLength(2);
    expect(runs[1].sql).toBe("SELECT 2 AS id LIMIT 1");
  } finally {
    finish();
  }
});

function _gridRecoveryBlock(state: ResultViewState) {
  let rows: Array<[number, string, number]> = [
    [1, "active", 10],
    [2, "pending", 20],
    [3, "pending", 30],
  ];
  if (state.filters.status) rows = rows.filter((row) => row[1] === "pending");
  if (state.sorts[0]?.direction === "desc") rows.reverse();
  return {
    columns: [
      { name: "id", data_type: "INTEGER" },
      { name: "status", data_type: "VARCHAR" },
      { name: "amount", data_type: "DOUBLE" },
    ],
    rows,
    start_row: 0,
    end_of_result: true,
  };
}
