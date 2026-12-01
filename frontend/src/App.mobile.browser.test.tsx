import { chooseControl } from "../test-support/chooseControl";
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
import { FIRST_ID, TABLE_COLUMNS, readingJsonPage, readingRows } from "../test-support/mobile/readingFixtures";
import { savedViewFactory } from "./viewer/testFactories";
import type { JsonPosition, StoredViewerState } from "./viewer/types";
import { draftStorageKeys } from "./viewer/draftKeys";
import type { WorkbookDataset, WorkbookSelection } from "./workbook/types";
import "@mantine/core/styles.css";
import "./styles.css";

const worker = setupWorker();

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
afterEach(() => worker.resetHandlers());
afterAll(() => worker.stop());

it.each(["table", "json"])("reopens the workbook %s result and draft on a fresh grant", async (result_view) => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
  const routes = baselineRoutes("workbook", "dark", { fileShared: false });
  const state = routes.find((route) => route.path === "/api/viewer/state")!.body as StoredViewerState;
  const identity = {
    ...state,
    launch: {
      thread: null,
      message: { channel_id: "C-WORKBOOK-RECOVERY", message_ts: "1700000000.000001" },
      shared_view_id: null,
    },
  };
  const selection: WorkbookSelection = { sheet_id: "1", table_name: "Orders", has_headers: true };
  const dataset = routes.find((route) => route.path === "/api/viewer/workbook/select")!.body as WorkbookDataset;
  const datasetId = "f".repeat(32);
  const resultId = "e".repeat(32);
  const draft = "SELECT id FROM data WHERE";
  const sql = "SELECT * FROM data LIMIT 300";
  const sorts = [{ column: "id", direction: "asc" }] satisfies ResultViewState["sorts"];
  const grid = { sorts, filters: {} };
  const tablePosition = { row: 80, column: null, page: 1 };
  const jsonPosition = { row: 32, offset: 0.35 };
  const calls: Array<"select" | "run"> = [];
  const jsonReads: QueryRowsRequest[] = [];
  const catalogRequests: string[] = [];
  worker.use(
    http.get("/api/viewer/state", () => HttpResponse.json(identity)),
    http.post("/api/viewer/workbook/select", async ({ request }) => {
      calls.push("select");
      expect(await request.json()).toEqual(selection);
      return HttpResponse.json({ ...dataset, dataset_id: datasetId, row_count: 300, columns: TABLE_COLUMNS });
    }),
    http.post("/api/viewer/query/run", async ({ request }) => {
      calls.push("run");
      const body = (await request.json()) as QueryRunBody;
      expect(body).toEqual({ sql, dataset_id: datasetId, start_row: 50, end_row: 100, ...grid });
      return HttpResponse.json({ result_id: resultId, block: readingRows(body.start_row, body.end_row) });
    }),
    http.post("/api/viewer/query/rows", async ({ request }) => {
      const body = (await request.json()) as QueryRowsRequest;
      expect(body.result_id).toBe(resultId);
      return HttpResponse.json(readingRows(body.start_row, body.end_row));
    }),
    http.post("/api/viewer/query/json", async ({ request }) => {
      const body = (await request.json()) as QueryRowsRequest;
      jsonReads.push(body);
      expect(body.result_id).toBe(resultId);
      return HttpResponse.json(readingJsonPage(body.start_row, body.end_row));
    }),
    ...mswFixtureHandlers(
      routes.filter(
        (route) =>
          ![
            "/api/viewer/state",
            "/api/viewer/workbook/select",
            "/api/viewer/query/run",
            "/api/viewer/query/rows",
            "/api/viewer/query/json",
          ].includes(route.path),
      ),
      (request) => {
        const path = new URL(request.url).pathname;
        if (path === "/api/viewer/workbook") catalogRequests.push(path);
      },
    ),
  );
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const recovery = { reference: "c".repeat(64), expires_at };
  const priorKey = draftStorageKeys(identity, "b".repeat(64)).key;
  const key = draftStorageKeys(identity, recovery.reference).key;
  localStorage.setItem(
    priorKey,
    JSON.stringify({
      sql: draft,
      executed_sql: sql,
      workbook_selection: selection,
      result_settings: { grid, columns: [] },
      result_view,
      position: tablePosition,
      json_position: jsonPosition,
      expires_at,
    }),
  );
  onTestFinished(() => {
    localStorage.removeItem(priorKey);
    localStorage.removeItem(key);
  });
  await render(<App api={createHostedApi(`synthetic-workbook-${result_view}`)} embedded recovery={recovery} />);
  await expect.element(page.getByRole("textbox", { name: "SQL query", exact: true })).toHaveTextContent(draft);
  if (result_view === "json") {
    await expect
      .poll(() => {
        const scroller = document.querySelector<HTMLElement>(".viewer__json-scroll");
        return scroller ? Math.abs(_jsonAnchorDelta(scroller, jsonPosition)) : Infinity;
      })
      .toBeLessThan(2);
    expect(jsonReads[0].start_row).toBe(25);
  } else {
    const result = page.getByRole("grid", { name: "" });
    await expect.element(result).toBeVisible();
    const api = getGridApi(result.element())!;
    await expect
      .poll(() => {
        const rowHeight = api.getDisplayedRowAtIndex(api.getFirstDisplayedRowIndex())?.rowHeight;
        return rowHeight ? Math.floor(api.getVerticalPixelRange().top / rowHeight) : null;
      })
      .toBe(tablePosition.row);
  }
  expect(calls).toEqual(["select", "run"]);
  expect(catalogRequests).toHaveLength(0);
  const saved = localStorage.getItem(key)!;
  expect(JSON.parse(saved)).toMatchObject({
    sql: draft,
    executed_sql: sql,
    workbook_selection: selection,
    result_view,
  });
  expect(saved).not.toContain(datasetId);
  expect(saved).not.toContain(resultId);

  const main = document.querySelector<HTMLElement>("main.viewer")!;
  const getPage = () => JSON.parse(localStorage.getItem(key)!).position?.page;
  await expect.poll(getPage).toBeGreaterThan(0.98);
  // Activate the button without Playwright first scrolling the reader to it.
  const changeDataset = page.getByRole("button", { name: "Change Dataset" });
  (changeDataset.element() as HTMLButtonElement).click();
  const cancel = page.getByRole("button", { name: "Cancel", exact: true });
  await expect.element(cancel).toBeVisible();
  main.scrollTop = 0;
  main.dispatchEvent(new Event("scroll"));
  await expect.poll(() => main.scrollTop).toBe(0);
  expect(getPage()).toBeGreaterThan(0.98);
  await commands.mobileTap(cancel.selector);
  await expect.poll(() => main.scrollTop / (main.scrollHeight - main.clientHeight)).toBeGreaterThan(0.98);
  expect(getPage()).toBeGreaterThan(0.98);
  const focus = document.activeElement!;
  expect([changeDataset.element(), main.querySelector(".viewer__result-pane:not([hidden])")]).toContain(focus);
  expect(focus.getBoundingClientRect().bottom).toBeGreaterThan(main.getBoundingClientRect().top);
  expect(focus.getBoundingClientRect().top).toBeLessThan(main.getBoundingClientRect().bottom);
  expect(calls).toEqual(["select", "run"]);
});

it("recovers the JSON object offset after touch reading and a fresh grant", async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
  const routes = baselineRoutes("file", "dark", { fileShared: false });
  const state = routes.find((route) => route.path === "/api/viewer/state")!.body as StoredViewerState;
  const identity = {
    ...state,
    launch: {
      thread: { channel_id: "C-JSON-POSITION", thread_ts: "1700000000.000001" },
      message: { channel_id: "C-JSON-POSITION", message_ts: "1700000000.000001" },
      shared_view_id: null,
    },
  };
  const jsonReads: QueryRowsRequest[] = [];
  worker.use(
    http.get("/api/viewer/state", () => HttpResponse.json(identity)),
    http.post("/api/viewer/query/json", async ({ request }) => {
      const body = (await request.json()) as QueryRowsRequest;
      jsonReads.push(body);
      return HttpResponse.json(readingJsonPage(body.start_row, body.end_row));
    }),
    ...mswFixtureHandlers(
      routes.filter((route) => !["/api/viewer/state", "/api/viewer/query/json"].includes(route.path)),
    ),
  );
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const firstRecovery = { reference: "8".repeat(64), expires_at };
  const nextRecovery = { reference: "9".repeat(64), expires_at };
  const firstKey = draftStorageKeys(identity, firstRecovery.reference).key;
  const nextKey = draftStorageKeys(identity, nextRecovery.reference).key;
  localStorage.setItem(
    firstKey,
    JSON.stringify({
      sql: "SELECT unfinished WHERE",
      executed_sql: "SELECT * FROM data",
      result_view: "json",
      json_position: { row: 32, offset: 0.35 },
      position: { row: 0, column: null, page: 1 },
      ...firstRecovery,
    }),
  );
  onTestFinished(() => {
    localStorage.removeItem(firstKey);
    localStorage.removeItem(nextKey);
  });
  const first = await render(
    <App api={createHostedApi("synthetic-json-position-first")} embedded recovery={firstRecovery} />,
  );
  await expect.poll(() => JSON.parse(localStorage.getItem(firstKey)!)?.json_position?.row).toBe(32);
  await expect.poll(() => document.querySelector('[data-json-row="32"]')).not.toBeNull();
  const scroller = document.querySelector<HTMLElement>(".viewer__json-scroll")!;
  await expect.poll(() => Math.abs(_jsonAnchorDelta(scroller, { row: 32, offset: 0.35 }))).toBeLessThan(2);
  expect(jsonReads[0].start_row).toBe(25);
  expect(jsonReads.every((request) => request.start_row >= 25)).toBe(true);
  const touch = page.elementLocator(scroller);
  await commands.mobilePan(touch.selector, { x: 0, y: 500 });
  await expect.poll(() => JSON.parse(localStorage.getItem(firstKey)!)?.json_position?.row).toBeGreaterThan(32);
  const moved = JSON.parse(localStorage.getItem(firstKey)!).json_position as JsonPosition;
  await first.unmount();
  const priorReads = jsonReads.length;
  await mobileViewport(900, 375);
  const next = await render(
    <App api={createHostedApi("synthetic-json-position-next")} embedded recovery={nextRecovery} />,
  );
  try {
    await expect.poll(() => document.querySelector(`[data-json-row="${moved.row}"]`)).not.toBeNull();
    const restored = document.querySelector<HTMLElement>(".viewer__json-scroll")!;
    await expect.poll(() => Math.abs(_jsonAnchorDelta(restored, moved))).toBeLessThan(2);
    expect(jsonReads[priorReads].start_row).toBe(Math.floor(moved.row / 25) * 25);
    await expect
      .element(page.getByRole("textbox", { name: "SQL query", exact: true }))
      .toHaveTextContent("SELECT unfinished WHERE");
    await mobileViewport(viewport.width, viewport.height);
    await expect.poll(() => Math.abs(_jsonAnchorDelta(restored, moved))).toBeLessThan(2);
    expect(JSON.parse(localStorage.getItem(nextKey)!).json_position).toEqual(moved);
    const header = document.querySelector<HTMLElement>(".viewer__json-header")!;
    expect(header.scrollWidth).toBeLessThanOrEqual(header.clientWidth);
    const stored = localStorage.getItem(nextKey)!;
    expect(stored).not.toContain("End of row");
    expect(stored).not.toContain("Delivery instructions for row");
    expect(Object.keys(JSON.parse(stored).json_position).sort()).toEqual(["offset", "row"]);
  } finally {
    await next.unmount();
  }
});

it("reopens the selected JSON view after a fresh grant and retains a later Table choice", async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
  const routes = baselineRoutes("file", "dark", { fileShared: false });
  const state = routes.find((route) => route.path === "/api/viewer/state")!.body as StoredViewerState;
  const identity = {
    ...state,
    launch: {
      thread: { channel_id: "C-JSON-VIEW", thread_ts: "1700000000.000001" },
      message: { channel_id: "C-JSON-VIEW", message_ts: "1700000000.000001" },
      shared_view_id: null,
    },
  };
  worker.use(
    http.get("/api/viewer/state", () => HttpResponse.json(identity)),
    http.post("/api/viewer/query/json", async ({ request }) => {
      const body = (await request.json()) as QueryRowsRequest;
      return HttpResponse.json(readingJsonPage(body.start_row, body.end_row));
    }),
    http.post("/api/viewer/preferences", async ({ request }) => {
      const body = (await request.json()) as { theme: string; expected_revision: number };
      return HttpResponse.json({ theme: body.theme, revision: body.expected_revision + 1 });
    }),
    ...mswFixtureHandlers(
      routes.filter((route) => !["/api/viewer/state", "/api/viewer/query/json"].includes(route.path)),
    ),
  );
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const firstRecovery = { reference: "6".repeat(64), expires_at };
  const nextRecovery = { reference: "7".repeat(64), expires_at };
  onTestFinished(() => {
    localStorage.removeItem(draftStorageKeys(identity, firstRecovery.reference).key);
    localStorage.removeItem(draftStorageKeys(identity, nextRecovery.reference).key);
  });
  const first = await render(
    <App api={createHostedApi("synthetic-json-view-first")} embedded recovery={firstRecovery} />,
  );
  await expect.element(page.getByRole("columnheader", { name: /^id\b/ })).toBeVisible();
  await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
  const picker = page.getByRole("combobox", { name: "View", exact: true });
  await commands.mobileTap(picker.selector);
  await expect.element(page.getByRole("option", { name: "JSON", exact: true })).toBeVisible();
  expect(page.getByRole("option", { name: "JSON", exact: true }).element().closest('[role="dialog"]')).not.toBeNull();
  await userEvent.keyboard("{Escape}");
  await expect.element(page.getByRole("dialog", { name: "Controls", exact: true })).toBeVisible();
  await commands.mobileTap(picker.selector);
  await commands.mobileTap(page.getByRole("option", { name: "JSON", exact: true }).selector);
  await commands.mobileTap(page.getByRole("button", { name: "Close Controls", exact: true }).selector);
  await expect.poll(() => document.querySelector(".viewer__json-record")?.textContent).toContain('"End of row 1"');
  await first.unmount();
  const next = await render(
    <App api={createHostedApi("synthetic-json-view-fresh")} embedded recovery={nextRecovery} />,
  );
  try {
    await expect.poll(() => document.querySelector(".viewer__json-record")?.textContent).toContain('"End of row 1"');
    await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
    await expect.element(page.getByRole("combobox", { name: "View", exact: true })).toHaveValue("JSON");
    await commands.mobileTap(page.getByRole("combobox", { name: "Theme", exact: true }).selector);
    await commands.mobileTap(page.getByRole("option", { name: "Light", exact: true }).selector);
    expect(document.querySelector("main.viewer")?.classList.contains("viewer--light")).toBe(true);
    await chooseControl(page.getByRole("combobox", { name: "View", exact: true }), "table");
    await commands.mobileTap(page.getByRole("button", { name: "Close Controls", exact: true }).selector);
    await expect.element(page.getByRole("columnheader", { name: /^id\b/ })).toBeVisible();
    await expect
      .poll(
        () => JSON.parse(localStorage.getItem(draftStorageKeys(identity, nextRecovery.reference).key)!)?.result_view,
      )
      .toBe("table");
  } finally {
    await next.unmount();
  }
});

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
    await chooseControl(views, `private:${view.id}`);
    await expect.element(views).toHaveValue(view.name);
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

it("restores a distant row, horizontal column and outer page position after a fresh landscape launch", async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
  const routes = baselineRoutes("file", "dark", { fileShared: false });
  const state = routes.find((route) => route.path === "/api/viewer/state")!.body as StoredViewerState;
  const identity = {
    ...state,
    launch: {
      thread: { channel_id: "C-SCROLL", thread_ts: "1700000000.000001" },
      message: { channel_id: "C-SCROLL", message_ts: "1700000000.000001" },
      shared_view_id: null,
    },
  };
  const reads: QueryRowsRequest[] = [];
  const runs: QueryRunBody[] = [];
  worker.use(
    http.get("/api/viewer/state", () => HttpResponse.json(identity)),
    http.get("/api/viewer/schema", () => HttpResponse.json({ columns: TABLE_COLUMNS })),
    http.post("/api/viewer/query/run", async ({ request }) => {
      const body = (await request.json()) as QueryRunBody;
      runs.push(body);
      return HttpResponse.json({ result_id: "6".repeat(32), block: readingRows(body.start_row, body.end_row) });
    }),
    http.post("/api/viewer/query/rows", async ({ request }) => {
      const body = (await request.json()) as QueryRowsRequest;
      reads.push(body);
      return HttpResponse.json(readingRows(body.start_row, body.end_row));
    }),
    ...mswFixtureHandlers(routes.filter((route) => ["/api/viewer/source"].includes(route.path))),
  );
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const firstRecovery = { reference: "3".repeat(64), expires_at };
  const nextRecovery = { reference: "4".repeat(64), expires_at };
  const key = draftStorageKeys(identity, firstRecovery.reference).key;
  onTestFinished(() => {
    localStorage.removeItem(key);
    localStorage.removeItem(draftStorageKeys(identity, nextRecovery.reference).key);
  });
  const first = await render(<App api={createHostedApi("synthetic-scroll-first")} embedded recovery={firstRecovery} />);
  await expect.element(page.getByRole("gridcell", { name: FIRST_ID.toString(), exact: true })).toBeVisible();
  const main = document.querySelector<HTMLElement>("main.viewer")!;
  main.scrollTop = main.scrollHeight;
  await expect.poll(() => JSON.parse(localStorage.getItem(key)!)?.position?.page).toBeGreaterThan(0.98);
  const scroller = document.querySelector<HTMLElement>(".ag-grid-viewport")!;
  const target = page.elementLocator(scroller);
  for (let swipe = 0; swipe < 4 && scroller.scrollLeft < scroller.scrollWidth - scroller.clientWidth; swipe++)
    await commands.mobilePan(target.selector, { x: 700, y: 0 });
  await expect.poll(() => JSON.parse(localStorage.getItem(key)!)?.position?.column).toBeTypeOf("string");
  for (let swipe = 0; swipe < 10 && (JSON.parse(localStorage.getItem(key)!)?.position?.row ?? 0) < 80; swipe++) {
    const before = JSON.parse(localStorage.getItem(key)!)?.position?.row ?? 0;
    await commands.mobilePan(target.selector, { x: 0, y: 500 });
    await expect.poll(() => JSON.parse(localStorage.getItem(key)!)?.position?.row).toBeGreaterThan(before);
  }
  const saved = JSON.parse(localStorage.getItem(key)!).position as { row: number; column: string; page: number };
  expect(saved.row).toBeGreaterThanOrEqual(80);
  expect(reads.some((request) => request.start_row >= 50)).toBe(true);
  const priorReads = reads.length;
  await first.unmount();
  await mobileViewport(900, 375);
  const next = await render(<App api={createHostedApi("synthetic-scroll-fresh")} embedded recovery={nextRecovery} />);
  try {
    await expect.element(page.getByRole("columnheader", { name: saved.column, exact: true })).toBeVisible();
    const api = getGridApi(page.getByRole("grid", { name: "" }).element())!;
    await expect
      .poll(() => api.getDisplayedRowAtIndex(saved.row)?.data?.c0)
      .toBe((FIRST_ID + BigInt(saved.row)).toString());
    await expect
      .poll(() => {
        const rendered = api.getDisplayedRowAtIndex(api.getFirstDisplayedRowIndex());
        return Math.floor(api.getVerticalPixelRange().top / (rendered?.rowHeight ?? 1));
      })
      .toBe(saved.row);
    const restoredMain = document.querySelector<HTMLElement>("main.viewer")!;
    await expect
      .poll(() => restoredMain.scrollTop / (restoredMain.scrollHeight - restoredMain.clientHeight))
      .toBeGreaterThan(0.98);
    const preflightRow = Math.floor(saved.row / 50) * 50;
    expect(runs).toHaveLength(2);
    expect(runs[1].start_row).toBe(preflightRow);
    expect(reads.slice(priorReads).some((request) => request.start_row === preflightRow)).toBe(false);
    await mobileViewport(viewport.width, viewport.height);
    await expect.poll(() => _leadingColumn(api)).toBe(saved.column);
    const nextKey = draftStorageKeys(identity, nextRecovery.reference).key;
    expect(JSON.parse(localStorage.getItem(nextKey)!).position).toMatchObject({ row: saved.row, column: saved.column });
    const nextScroller = document.querySelector<HTMLElement>(".ag-grid-viewport")!;
    await commands.mobilePan(page.elementLocator(nextScroller).selector, { x: -400, y: 0 });
    await expect.poll(() => JSON.parse(localStorage.getItem(nextKey)!)?.position?.column).not.toBe(saved.column);
    const moved = JSON.parse(localStorage.getItem(nextKey)!).position;
    await mobileViewport(900, 375);
    expect(JSON.parse(localStorage.getItem(nextKey)!).position.column).toBe(moved.column);
    await mobileViewport(viewport.width, viewport.height);
    await expect.poll(() => _leadingColumn(api)).toBe(moved.column);
    expect(JSON.parse(localStorage.getItem(nextKey)!).position).toMatchObject({ row: moved.row, column: moved.column });
  } finally {
    await next.unmount();
  }
});

it.each([
  { row: 900, expected: 0 },
  { row: 85, expected: 59 },
])("bounds reads when saved row $row exceeds an unknown new result end", async ({ row, expected }) => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
  const routes = baselineRoutes("file", "dark", { fileShared: false });
  const state = routes.find((route) => route.path === "/api/viewer/state")!.body as StoredViewerState;
  const recovery = { reference: "5".repeat(64), expires_at: Math.floor(Date.now() / 1000) + 600 };
  const key = draftStorageKeys(state, recovery.reference).key;
  localStorage.setItem(
    key,
    JSON.stringify({
      sql: "SELECT * FROM data",
      executed_sql: "SELECT * FROM data",
      position: { row, column: null, page: 1 },
      ...recovery,
    }),
  );
  onTestFinished(() => localStorage.removeItem(key));
  const runs: QueryRunBody[] = [];
  const reads: QueryRowsRequest[] = [];
  const block = (start: number, end: number) => ({
    ...readingRows(start, Math.min(end, 60)),
    end_of_result: end >= 60,
  });
  worker.use(
    http.post("/api/viewer/query/run", async ({ request }) => {
      const body = (await request.json()) as QueryRunBody;
      runs.push(body);
      return HttpResponse.json({ result_id: "7".repeat(32), block: block(body.start_row, body.end_row) });
    }),
    http.post("/api/viewer/query/rows", async ({ request }) => {
      const body = (await request.json()) as QueryRowsRequest;
      reads.push(body);
      return HttpResponse.json(block(body.start_row, body.end_row));
    }),
    ...mswFixtureHandlers(
      routes.filter((route) => !["/api/viewer/query/run", "/api/viewer/query/rows"].includes(route.path)),
    ),
  );
  const ui = await render(<App api={createHostedApi("synthetic-shorter-scroll")} embedded recovery={recovery} />);
  try {
    await expect
      .element(page.getByRole("gridcell", { name: (FIRST_ID + BigInt(expected)).toString(), exact: true }))
      .toBeVisible();
    await expect.poll(() => JSON.parse(localStorage.getItem(key)!).position.row).toBe(expected);
    expect(runs).toHaveLength(1);
    expect(runs[0].start_row).toBe(Math.floor(row / 50) * 50);
    expect(reads.length).toBeLessThanOrEqual(1);
    expect(reads.every((request) => request.start_row === 0)).toBe(true);
  } finally {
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

function _jsonAnchorDelta(scroller: HTMLElement, position: JsonPosition): number {
  const record = scroller.querySelector<HTMLElement>(`[data-json-row="${position.row}"]`);
  if (!record) return Infinity;
  const bounds = record.getBoundingClientRect();
  return bounds.top + bounds.height * position.offset - scroller.getBoundingClientRect().top;
}

function _leadingColumn(api: NonNullable<ReturnType<typeof getGridApi>>): string | null {
  const left = api.getHorizontalPixelRange().left;
  if (left <= 0) return null;
  return (
    api
      .getDisplayedCenterColumns()
      .find((column) => (column.getLeft() ?? 0) + column.getActualWidth() > left + 1)
      ?.getColId() ?? null
  );
}
