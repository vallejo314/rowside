// @vitest-environment jsdom
import { act } from "react";
import { cleanup, render, type RenderResult } from "@testing-library/react";
import { Factory } from "fishery";
import { http, HttpResponse, type HttpHandler } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import type { ResultViewState } from "../api/contracts";
import type { DatabaseCatalog, DatabaseResource } from "../api/databaseApi";
import type {
  DatabaseLaunch,
  DatabaseSavedView,
  DatabaseSavedViewDefinition,
  DatabaseStoredState,
} from "../api/databaseStateApi";
import { queryRunResponseFactory } from "../api/testFactories";
import type { ColumnLayout } from "../viewer/contracts";
import { DatabaseReader } from "./DatabaseReader";

type ReaderMocks = {
  launch?: DatabaseLaunch | ((request: Request) => DatabaseLaunch);
  resources?: DatabaseResource[];
  catalog?: DatabaseCatalog;
  state?: DatabaseStoredState | (() => DatabaseStoredState);
  run?: (request: Request) => Response | Promise<Response>;
  rows?: (request: Request) => Response | Promise<Response>;
  handlers?: HttpHandler[];
};

const savedViewFactory = Factory.define<DatabaseSavedView>(({ sequence }) => ({
  kind: "private",
  id: sequence.toString(16).padStart(32, "0"),
  name: "Orders",
  revision: 1,
  definition: {
    version: 2,
    source: { kind: "database", resource_id: "demo-analytics" },
    sql: "SELECT status FROM demo.orders",
    grid: { sorts: [], filters: {} },
    columns: [],
    result_view: "table",
  },
}));
const server = setupServer();

const gridEvents = vi.hoisted(() => ({
  states: new Map<string, (grid: ResultViewState) => void>(),
  columns: new Map<string, (columns: ColumnLayout[]) => void>(),
}));

vi.mock("../sql/SqlEditor", () => ({
  SqlEditor: ({
    sqlDraft,
    onSqlDraftChange,
    onRun,
  }: {
    sqlDraft: string;
    onSqlDraftChange: (sql: string) => void;
    onRun: (sql: string) => Promise<void>;
  }) => (
    <div>
      <input
        aria-label="SQL draft"
        value={sqlDraft}
        onChange={(event) => onSqlDraftChange(event.currentTarget.value)}
      />
      <button onClick={() => void onRun(sqlDraft).catch(() => {})}>Run</button>
      <button onClick={() => onSqlDraftChange("DELETE FROM demo.orders")}>Edit Draft</button>
    </div>
  ),
}));
vi.mock("../grid/QueryGrid", () => ({
  QueryGrid: ({
    resultId,
    initialGridState,
    columnLayout,
    onResultViewStateChange,
    onColumnLayoutChange,
  }: {
    resultId: string;
    initialGridState: ResultViewState;
    columnLayout: ColumnLayout[];
    onResultViewStateChange: (grid: ResultViewState) => void;
    onColumnLayoutChange: (columns: ColumnLayout[]) => void;
  }) => {
    gridEvents.states.set(resultId, onResultViewStateChange);
    gridEvents.columns.set(resultId, onColumnLayoutChange);
    return (
      <div data-result-id={resultId} data-column-layout={JSON.stringify(columnLayout)}>
        Grid {resultId} {JSON.stringify(initialGridState)} {columnLayout.length}
      </div>
    );
  },
}));
vi.mock("../grid/gridSetup", () => ({ viewerTheme: {} }));
vi.mock("../json/JsonResultView", () => ({ JsonResultView: () => <div>JSON result</div> }));

beforeAll(() => server.listen({ onUnhandledRequest: "error" }));

beforeEach(() => {
  gridEvents.states.clear();
  gridEvents.columns.clear();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  cleanup();
  server.resetHandlers();
  vi.unstubAllGlobals();
});
afterAll(() => server.close());

it.each([
  ["valid", 200],
  ["expired", 410],
  ["denied", 404],
  ["session expired", 401],
])("checks a %s result when switching back without rerunning SQL", async (_label, status) => {
  let runs = 0;
  _mockReader({
    resources: [
      { id: "demo-analytics", label: "Demo Analytics", kind: "postgres" },
      { id: "other-data", label: "Other Data", kind: "postgres" },
    ],
    catalog: {
      database_name: "rowside_demo",
      columns: [
        { schema_name: "demo", table_name: "orders", column_name: "id", data_type: "integer", relation_kind: "table" },
      ],
    },
    rows: () => {
      if (status === 200) return response({ columns: [], rows: [], start_row: 0, end_of_result: true });
      return new Response(
        JSON.stringify({
          detail:
            status === 410
              ? { code: "expired_result", message: "Result expired" }
              : status === 401
                ? "Invalid or expired viewer session"
                : "Database resource is unavailable",
        }),
        { status },
      );
    },
    run: async (request) => {
      runs++;
      const body = (await request.json()) as { resource_id: string; sql: string };
      expect(body).toMatchObject({ resource_id: "demo-analytics", sql: 'SELECT * FROM "demo"."orders" LIMIT 1000' });
      return response(queryRunResponseFactory.build({ result_id: "result-1" }));
    },
  });
  const { container: node, unmount } = await _mountReader();

  await chooseSource(node, "demo-analytics");
  const header = node.querySelector("header.viewer__header");
  expect(header?.querySelector("h1")?.textContent).toBe("PostgreSQL Reader");
  expect(header?.querySelector(".viewer__description")).toBeNull();
  expect(header?.querySelector('section[aria-label="Saved Views"]')).not.toBeNull();
  expect(header?.querySelector('[aria-label="Database Source"]')).not.toBeNull();
  expect(node.textContent).toContain("demo");
  await useRelation(node, "orders");
  expect((node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement).value).toContain('"demo"."orders"');
  await act(async () => button(node, "Run").click());
  expect(header?.querySelector('[aria-label="Result View"]')).not.toBeNull();
  expect(header?.querySelector('[aria-label="Export Query Result"]')).not.toBeNull();
  expect(node.querySelector('.viewer__result-area [aria-label="Result View"]')).toBeNull();
  expect(node.textContent).toContain("Grid result-1");
  await changeInput(node.querySelector('[aria-label="Search Database"]') as HTMLInputElement, "orders");
  const grid = node.querySelector('[data-result-id="result-1"]');
  const tableRow = node.querySelector('[data-kind="table"]');
  button(node, "Collapse Database Pane").focus();
  await act(async () => button(node, "Collapse Database Pane").click());
  expect(button(node, "Expand Database Pane").getAttribute("aria-expanded")).toBe("false");
  expect(document.activeElement).toBe(button(node, "Expand Database Pane"));
  expect(node.querySelector('aside [aria-label="Database Explorer"]')).not.toBeNull();
  expect(node.querySelector("#database-tree-content")?.hasAttribute("hidden")).toBe(true);
  expect(node.querySelector('[data-result-id="result-1"]')).toBe(grid);
  await act(async () => button(node, "Expand Database Pane").click());
  expect(button(node, "Collapse Database Pane").getAttribute("aria-expanded")).toBe("true");
  expect(node.querySelector("#database-tree-content")?.hasAttribute("hidden")).toBe(false);
  expect((node.querySelector('[aria-label="Search Database"]') as HTMLInputElement).value).toBe("orders");
  expect(node.querySelector('[data-kind="table"]')).toBe(tableRow);
  expect(node.querySelector('[data-result-id="result-1"]')).toBe(grid);
  await act(async () => {
    const select = node.querySelector('[aria-label="Result View"]') as HTMLSelectElement;
    select.value = "json";
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  expect(node.textContent).toContain("JSON result");

  await changeInput(node.querySelector('[aria-label="Search Database"]') as HTMLInputElement, "missing");
  await chooseSource(node, "other-data");
  expect(node.textContent).not.toContain("Grid result-1");
  await chooseSource(node, "demo-analytics");
  expect((node.querySelector('[aria-label="Search Database"]') as HTMLInputElement).value).toBe("");
  if (status === 200) expect(node.textContent).toContain("Grid result-1");
  else {
    expect(node.textContent).not.toContain("Grid result-1");
    expect(node.textContent).toContain(
      status === 410
        ? "This SQL result expired"
        : status === 401
          ? "Invalid or expired viewer session"
          : "Database resource is unavailable",
    );
  }
  expect(runs).toBe(1);
  unmount();
});

it("opens the explorer as a narrow drawer and quotes a selected relation without running it", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query.includes("max-width: 64rem"),
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  const run = vi.fn(async () => response(queryRunResponseFactory.build()));
  _mockReader({
    catalog: {
      database_name: "rowside_demo",
      columns: [
        {
          schema_name: "demo",
          table_name: 'odd"name',
          column_name: "id",
          data_type: "integer",
          relation_kind: "table",
        },
      ],
    },
    run,
  });
  const { container: node, unmount } = await _mountReader();
  await chooseSource(node, "demo-analytics");

  expect(button(node, "Browse Database").getAttribute("aria-expanded")).toBe("false");
  await act(async () => button(node, "Browse Database").click());
  const dialog = await vi.waitFor(() => {
    const element = document.querySelector('[role="dialog"]') as HTMLElement | null;
    if (!element) throw new Error("Database schema drawer has not opened");
    return element;
  });
  await act(async () => (dialog.querySelector('[data-kind="tables"]') as HTMLElement).click());
  expect(dialog.textContent).toContain('odd"name');
  await changeInput(dialog.querySelector('[aria-label="Search Database"]') as HTMLInputElement, "odd");
  await act(async () => dialog.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
  expect(button(node, "Browse Database").getAttribute("aria-expanded")).toBe("false");
  await act(async () => new Promise((resolve) => setTimeout(resolve, 350)));
  await act(async () => button(node, "Browse Database").click());
  const reopened = await vi.waitFor(() => {
    const element = document.querySelector('[role="dialog"]') as HTMLElement | null;
    if (!element) throw new Error("Database schema drawer has not reopened");
    return element;
  });
  expect((reopened.querySelector('[aria-label="Search Database"]') as HTMLInputElement).value).toBe("odd");
  const table = reopened.querySelector<HTMLElement>('[data-kind="table"]');
  if (!table) throw new Error("Missing table row");
  const contextEvent = new MouseEvent("contextmenu", {
    bubbles: true,
    cancelable: true,
    button: 2,
    clientX: 80,
    clientY: 80,
  });
  await act(async () => table.dispatchEvent(contextEvent));
  expect(contextEvent.defaultPrevented).toBe(true);
  const queryItem = await vi.waitFor(() => {
    const item = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(
      (element) => element.textContent === "Query...",
    );
    if (!item) throw new Error("Missing table context menu");
    return item;
  });
  await act(async () => queryItem.click());
  expect((node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement).value).toBe(
    'SELECT * FROM "demo"."odd""name" LIMIT 1000',
  );
  expect(button(node, "Browse Database").getAttribute("aria-expanded")).toBe("false");
  expect(run).not.toHaveBeenCalled();
  unmount();
});

it("keeps explorer search and tree state across a breakpoint change without reopening the drawer", async () => {
  let narrow = false;
  const listeners = new Set<(event: { matches: boolean }) => void>();
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query.includes("max-width: 64rem") && narrow,
    media: query,
    addEventListener: (name: string, listener: (event: { matches: boolean }) => void) => {
      if (query.includes("max-width: 64rem") && name === "change") listeners.add(listener);
    },
    removeEventListener: (_name: string, listener: (event: { matches: boolean }) => void) => listeners.delete(listener),
  }));
  const resize = async (matches: boolean) => {
    narrow = matches;
    await act(async () => listeners.forEach((listener) => listener({ matches })));
  };
  _mockReader({
    catalog: {
      database_name: "rowside_demo",
      columns: [
        { schema_name: "demo", table_name: "orders", column_name: "id", data_type: "integer", relation_kind: "table" },
      ],
    },
  });
  const { container: node, unmount } = await _mountReader();
  await chooseSource(node, "demo-analytics");
  await changeInput(node.querySelector('[aria-label="Search Database"]') as HTMLInputElement, "orders");
  await act(async () => (node.querySelector('[data-kind="table"]') as HTMLElement).click());
  expect(button(node, "Use Query").disabled).toBe(false);
  await act(async () => button(node, "Collapse All").click());
  expect(node.querySelector('[data-kind="table"]')).toBeNull();

  await resize(true);
  expect(button(node, "Browse Database").getAttribute("aria-expanded")).toBe("false");
  await act(async () => button(node, "Browse Database").click());
  let dialog = document.querySelector<HTMLElement>('[role="dialog"]');
  if (!dialog) throw new Error("Missing database drawer");
  expect((dialog.querySelector('[aria-label="Search Database"]') as HTMLInputElement).value).toBe("orders");
  expect(button(dialog, "Use Query").disabled).toBe(false);
  expect(dialog.querySelector('[data-kind="table"]')).toBeNull();

  await resize(false);
  await resize(true);
  expect(button(node, "Browse Database").getAttribute("aria-expanded")).toBe("false");
  await act(async () => button(node, "Browse Database").click());
  dialog = document.querySelector<HTMLElement>('[role="dialog"]');
  if (!dialog) throw new Error("Missing restored database drawer");
  expect((dialog.querySelector('[aria-label="Search Database"]') as HTMLInputElement).value).toBe("orders");
  expect(button(dialog, "Use Query").disabled).toBe(false);
  expect(dialog.querySelector('[data-kind="table"]')).toBeNull();
  unmount();
});

it("ignores grid callbacks from a result replaced by a newer Run", async () => {
  let runs = 0;
  _mockReader({
    catalog: {
      database_name: "rowside_demo",
      columns: [
        { schema_name: "demo", table_name: "orders", column_name: "id", data_type: "integer", relation_kind: "table" },
      ],
    },
    run: () => response(queryRunResponseFactory.build({ result_id: `result-${++runs}` })),
  });
  const { container: node, unmount } = await _mountReader();
  await chooseSource(node, "demo-analytics");
  await useRelation(node, "orders");
  await act(async () => button(node, "Run").click());
  await act(async () => button(node, "Run").click());
  await act(async () => {
    gridEvents.states.get("result-1")?.({ sorts: [{ column: "id", direction: "desc" }], filters: {} });
    gridEvents.columns.get("result-1")?.([
      { column: "id", data_type: "INTEGER", width: 240, flex: null, hidden: true, pinned: null },
    ]);
  });
  const current = node.querySelector('[data-result-id="result-2"]');
  expect(current?.textContent).toContain('"sorts":[]');
  expect(current?.textContent).toMatch(/\s0$/);
  unmount();
});

it("opens a shared Item with its saved filters on the first Run", async () => {
  const view = savedViewFactory.build({
    kind: "shared",
    name: "Paid Orders",
    definition: {
      grid: {
        sorts: [{ column: "status", direction: "asc" }],
        filters: { status: { kind: "text", operator: "equals", value: "paid" } },
      },
      columns: [{ column: "status", data_type: "VARCHAR", width: 240, flex: null, hidden: false, pinned: "left" }],
    },
  });
  const { definition } = view;
  const run = vi.fn(async (request: Request) => {
    expect(await request.json()).toMatchObject({
      resource_id: "demo-analytics",
      sql: definition.sql,
      sorts: definition.grid.sorts,
      filters: definition.grid.filters,
    });
    return response(
      queryRunResponseFactory.build({
        result_id: "saved-result",
        block: {
          columns: [{ name: "status", data_type: "VARCHAR" }],
          rows: [["paid"]],
        },
      }),
    );
  });
  _mockReader({
    launch: {
      resource_id: "demo-analytics",
      launch: { thread: { channel_id: "C1", thread_ts: "123.456" }, shared_view_id: view.id },
      initial_view: { source: definition.source, view },
    },
    state: { views: [view], initial_view: null },
    run,
  });
  const { container: node, unmount } = await _mountReader();
  expect(node.textContent).toContain("Grid saved-result");
  const grid = node.querySelector('[data-result-id="saved-result"]');
  expect(JSON.parse(grid?.getAttribute("data-column-layout") ?? "null")).toEqual(definition.columns);
  expect((node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement).value).toBe(definition.sql);
  expect(run).toHaveBeenCalledOnce();
  unmount();
});

it("shows a placeholder until an initial shared view and its result are ready", async () => {
  const view = savedViewFactory.build({
    kind: "shared",
    name: "Paid Orders",
  });
  let finishRun: (result: Response) => void = () => {};
  const run = new Promise<Response>((resolve) => {
    finishRun = resolve;
  });
  _mockReader({
    launch: {
      resource_id: "demo-analytics",
      launch: { thread: null, shared_view_id: view.id },
      initial_view: { source: view.definition.source, view },
    },
    catalog: {
      database_name: "rowside_demo",
      columns: [
        { schema_name: "demo", table_name: "orders", column_name: "id", data_type: "integer", relation_kind: "table" },
      ],
    },
    state: { views: [view], initial_view: null },
    run: () => run,
  });
  const { container: node, unmount } = await _mountReader();

  expect(node.querySelector('[role="status"]')?.textContent).toContain("Opening Paid Orders…");
  expect(node.querySelector('[aria-label="SQL draft"]')).toBeNull();
  expect(node.querySelector('[aria-busy="true"]')).not.toBeNull();
  await act(async () => (node.querySelector('[data-kind="tables"]') as HTMLElement).click());
  await act(async () => (node.querySelector('[data-kind="table"]') as HTMLElement).click());
  expect(button(node, "Use Query").disabled).toBe(true);
  await act(async () => button(node, "Use Query").click());
  expect(node.querySelector('[aria-label="SQL draft"]')).toBeNull();
  expect(node.querySelector('[role="status"]')?.textContent).toContain("Opening Paid Orders…");

  await act(async () =>
    finishRun(
      response(
        queryRunResponseFactory.build({
          result_id: "paid-result",
          block: {
            columns: [{ name: "status", data_type: "VARCHAR" }],
            rows: [["paid"]],
          },
        }),
      ),
    ),
  );
  expect((node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement).value).toBe(view.definition.sql);
  expect(node.textContent).toContain("Grid paid-result");
  expect(node.textContent).not.toContain("Opening Paid Orders…");
  unmount();
});

it("retries a failed database launch from the error control", async () => {
  const view = savedViewFactory.build({ kind: "shared" });
  let launches = 0;
  _mockReader({ run: () => response(queryRunResponseFactory.build({ result_id: "launch-retry-result" })) });
  server.use(
    http.get("*/api/viewer/database/launch", () => {
      if (++launches === 1) return HttpResponse.json({ detail: "Launch unavailable" }, { status: 503 });
      return HttpResponse.json({
        resource_id: "demo-analytics",
        initial_view: { source: view.definition.source, view },
        launch: { thread: null, shared_view_id: view.id },
      });
    }),
  );
  const { container: node } = await _mountReader();
  expect(node.textContent).toContain("Launch unavailable");
  expect(button(node, "Retry Launch").disabled).toBe(false);
  await act(async () => button(node, "Retry Launch").click());
  await vi.waitFor(() => expect(node.textContent).toContain("Grid launch-retry-result"));
  expect(node.textContent).not.toContain("Launch unavailable");
  expect(launches).toBe(2);
});

it("retries the initial saved query with the latest launch definition", async () => {
  const view = savedViewFactory.build({ kind: "shared" });
  const newer = { ...view, revision: 2, definition: { ...view.definition, sql: "SELECT 2" } };
  let launches = 0;
  const sql: string[] = [];
  _mockReader({
    launch: () => {
      const target = ++launches === 1 ? view : newer;
      return {
        resource_id: "demo-analytics",
        initial_view: { source: target.definition.source, view: target },
        launch: { thread: null, shared_view_id: view.id },
      };
    },
    run: async (request) => {
      sql.push(((await request.json()) as { sql: string }).sql);
      return sql.length === 1
        ? HttpResponse.json({ detail: "Database unavailable" }, { status: 503 })
        : response(queryRunResponseFactory.build({ result_id: "query-retry-result" }));
    },
  });
  const { container: node } = await _mountReader();
  await vi.waitFor(() => expect(node.textContent).toContain("Database unavailable"));
  expect(button(node, "Retry Saved View").disabled).toBe(false);
  await act(async () => button(node, "Retry Saved View").click());
  await vi.waitFor(() => expect(node.textContent).toContain("Grid query-retry-result"));
  expect(sql).toEqual([view.definition.sql, "SELECT 2"]);
  expect(node.textContent).not.toContain("Retry Saved View");
});

it("identifies the older export when a new query exceeds the row limit", async () => {
  let runs = 0;
  _mockReader({
    run: () => {
      if (++runs === 1) return response(queryRunResponseFactory.build({ result_id: "old-result" }));
      return new Response(
        JSON.stringify({
          detail: {
            code: "result_too_large",
            message: "Query returns more than 10,000 rows. Add WHERE or LIMIT to run and export a smaller result.",
          },
        }),
        { status: 413 },
      );
    },
  });
  const { container: node, unmount } = await _mountReader();
  await chooseSource(node, "demo-analytics");
  await changeInput(
    node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement,
    "SELECT id FROM demo.orders LIMIT 1",
  );
  await act(async () => button(node, "Run").click());
  await changeInput(node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement, "SELECT id FROM demo.orders");
  await act(async () => button(node, "Run").click());

  expect(runs).toBe(2);
  expect(node.textContent).toContain("Grid old-result");
  expect(node.querySelector('[aria-label="Export Query Result"]')).not.toBeNull();
  expect(node.textContent).toContain("The previous query result is still shown. Export downloads that result.");
  unmount();
});

it("keeps the previous query and result while another saved view opens or fails", async () => {
  const view = savedViewFactory.build({
    name: "Paid Orders",
  });
  let failRun: (cause: Error) => void = () => {};
  const failingRun = new Promise<Response>((_, reject) => {
    failRun = reject;
  });
  let finishRetry: (result: Response) => void = () => {};
  const retryRun = new Promise<Response>((resolve) => {
    finishRetry = resolve;
  });
  let runs = 0;
  _mockReader({
    catalog: {
      database_name: "rowside_demo",
      columns: [
        { schema_name: "demo", table_name: "orders", column_name: "id", data_type: "integer", relation_kind: "table" },
      ],
    },
    state: { views: [view], initial_view: null },
  });
  // MSW returns HTTP 500 when a handler throws, so this test stubs fetch to reject.
  const interceptedFetch = globalThis.fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (!String(input).endsWith("/run")) return interceptedFetch(input, init);
      if (++runs === 1) return Promise.resolve(response(queryRunResponseFactory.build({ result_id: "old-result" })));
      return runs === 2 ? failingRun : retryRun;
    }),
  );
  const { container: node, unmount } = await _mountReader();
  await chooseSource(node, "demo-analytics");
  await useRelation(node, "orders");
  await changeInput(node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement, "SELECT 1");
  await act(async () => button(node, "Run").click());
  expect(node.textContent).toContain("Grid old-result");
  const oldGrid = node.querySelector('[data-result-id="old-result"]');

  await act(async () => {
    const select = node.querySelector('select[aria-label="Saved Views"]') as HTMLSelectElement;
    expect(select.disabled).toBe(false);
    select.value = `private:${view.id}`;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  expect(runs).toBe(2);
  expect(node.textContent).toContain("Opening Paid Orders…");
  expect(button(node, "Use Query").disabled).toBe(true);
  await act(async () => button(node, "Use Query").click());
  expect((node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement).value).toBe("SELECT 1");
  expect(node.querySelector('[data-result-id="old-result"]')).toBe(oldGrid);
  expect(node.querySelector("[inert]")).not.toBeNull();

  await act(async () => failRun(new Error("View query failed")));
  expect(node.textContent).toContain("View query failed");
  expect(node.textContent).toContain("The previous query result is still shown. Export downloads that result.");
  expect(node.textContent).not.toContain("Opening Paid Orders…");
  expect((node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement).value).toBe("SELECT 1");
  expect(node.querySelector('[data-result-id="old-result"]')).toBe(oldGrid);
  expect(node.querySelector("[inert]")).toBeNull();
  expect(button(node, "Use Query").disabled).toBe(false);
  await act(async () => {
    const select = node.querySelector('select[aria-label="Saved Views"]') as HTMLSelectElement;
    select.value = `private:${view.id}`;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  expect(node.querySelector('[data-result-id="old-result"]')).toBe(oldGrid);
  await act(async () =>
    finishRetry(
      response(
        queryRunResponseFactory.build({
          result_id: "new-result",
          block: {
            columns: [{ name: "status", data_type: "VARCHAR" }],
            rows: [["paid"]],
          },
        }),
      ),
    ),
  );
  expect((node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement).value).toBe(view.definition.sql);
  expect(node.textContent).toContain("Grid new-result");
  expect(node.textContent).not.toContain("Grid old-result");
  expect(button(node, "Use Query").disabled).toBe(false);
  unmount();
});

it("saves successful SQL and shares it from the verified Slack thread", async () => {
  let runs = 0;
  let savedSql = "";
  let sharingOperation = "";
  let views: DatabaseSavedView[] = [];
  _mockReader({
    launch: {
      resource_id: null,
      launch: { thread: { channel_id: "C1", thread_ts: "123.456" }, shared_view_id: null },
      initial_view: null,
    },
    catalog: {
      database_name: "rowside_demo",
      columns: [
        { schema_name: "demo", table_name: "orders", column_name: "id", data_type: "integer", relation_kind: "table" },
      ],
    },
    state: () => ({ views, initial_view: null }),
    run: () => response(queryRunResponseFactory.build({ result_id: `result-${++runs}` })),
    handlers: [
      http.post("*/api/viewer/database/:resourceId/views/share", async ({ request }) => {
        const body = (await request.json()) as { operation_id: string; private_view_id: string };
        sharingOperation = body.operation_id;
        expect(body.private_view_id).toBe("b".repeat(32));
        const shared: DatabaseSavedView = {
          id: "c".repeat(32),
          kind: "shared",
          name: "Orders",
          revision: 1,
          definition: views[0].definition,
        };
        views = [...views, shared];
        return HttpResponse.json(shared);
      }),
      http.post("*/api/viewer/database/:resourceId/views", async ({ request }) => {
        const body = (await request.json()) as { name: string; definition: DatabaseSavedViewDefinition };
        savedSql = body.definition.sql;
        const view: DatabaseSavedView = {
          id: "b".repeat(32),
          kind: "private",
          name: body.name,
          revision: 1,
          definition: body.definition,
        };
        views = [view];
        return HttpResponse.json(view);
      }),
    ],
  });
  const { container: node, unmount } = await _mountReader();
  await chooseSource(node, "demo-analytics");
  await useRelation(node, "orders");
  await act(async () => button(node, "Run").click());
  await act(async () => button(node, "Edit Draft").click());
  await changeInput(node.querySelector('[aria-label="View Name"]') as HTMLInputElement, "Orders");
  await act(async () => button(node, "Save View").click());
  expect(savedSql).toBe('SELECT * FROM "demo"."orders" LIMIT 1000');
  expect(runs).toBe(1);
  expect(node.textContent).toContain("Update View");
  await act(async () => button(node, "Share View").click());
  expect(sharingOperation).toMatch(/^[0-9a-f]{32}$/);
  expect(node.textContent).toContain("Copy to Private");
  unmount();
});

it("copies a shared view to private and deletes the copy without losing its result", async () => {
  const shared = savedViewFactory.build({ kind: "shared", name: "Team Orders" });
  const copied = savedViewFactory.build({ name: "Team Orders Copy", definition: shared.definition });
  let views = [shared];
  const operations: Array<{ path: string; body: unknown }> = [];
  _mockReader({
    launch: {
      resource_id: "demo-analytics",
      launch: { thread: null, shared_view_id: shared.id },
      initial_view: { source: shared.definition.source, view: shared },
    },
    state: () => ({ views, initial_view: null }),
    run: () => response(queryRunResponseFactory.build({ result_id: "shared-result" })),
    handlers: [
      http.post("*/api/viewer/database/:resourceId/shared-views/copy-private", async ({ request }) => {
        operations.push({ path: "copy", body: await request.json() });
        views = [shared, copied];
        return HttpResponse.json(copied);
      }),
      http.post("*/api/viewer/database/:resourceId/views/delete", async ({ request }) => {
        operations.push({ path: "delete", body: await request.json() });
        views = [shared];
        return HttpResponse.json({});
      }),
    ],
  });
  const { container: node, unmount } = await _mountReader();
  expect(node.textContent).toContain("Grid shared-result");

  await act(async () => button(node, "Copy to Private").click());
  expect(operations[0]).toEqual({
    path: "copy",
    body: { shared_view_id: shared.id, expected_revision: shared.revision },
  });
  await vi.waitFor(() =>
    expect((node.querySelector('select[aria-label="Saved Views"]') as HTMLSelectElement).value).toBe(
      `private:${copied.id}`,
    ),
  );
  expect(node.textContent).toContain("Grid shared-result");

  await act(async () => button(node, "Delete View").click());
  expect(operations[1]).toEqual({
    path: "delete",
    body: { view_id: copied.id, expected_revision: copied.revision },
  });
  await vi.waitFor(() =>
    expect((node.querySelector('select[aria-label="Saved Views"]') as HTMLSelectElement).value).toBe(""),
  );
  expect(node.textContent).toContain("Grid shared-result");
  unmount();
});

it("exports the retained result after a failed Run using that result's grid state", async () => {
  let runs = 0;
  const exports: unknown[] = [];
  _mockReader({
    run: () =>
      ++runs === 1
        ? response(queryRunResponseFactory.build({ result_id: "retained-result" }))
        : new Response(JSON.stringify({ detail: { code: "result_too_large", message: "Too many rows" } }), {
            status: 413,
          }),
    handlers: [
      http.post("*/api/viewer/database/query/export/csv", async ({ request }) => {
        exports.push(await request.json());
        return HttpResponse.json({ download_path: "/api/export/retained.csv", expires_in_seconds: 60 });
      }),
    ],
  });
  const { container: node, unmount } = await _mountReader();
  await chooseSource(node, "demo-analytics");
  await changeInput(node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement, "SELECT 1");
  await act(async () => button(node, "Run").click());
  await act(async () =>
    gridEvents.states.get("retained-result")?.({ sorts: [{ column: "id", direction: "desc" }], filters: {} }),
  );
  await changeInput(node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement, "SELECT 2");
  await act(async () => button(node, "Run").click());
  await act(async () => {
    const select = node.querySelector('[aria-label="Export Query Result"]') as HTMLSelectElement;
    select.value = "csv";
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  expect(exports).toEqual([
    {
      resource_id: "demo-analytics",
      result_id: "retained-result",
      sorts: [{ column: "id", direction: "desc" }],
      filters: {},
    },
  ]);
  expect(node.textContent).toContain("The previous query result is still shown. Export downloads that result.");
  unmount();
});

it("keeps a prepared export for equivalent filters but clears it when a filter changes", async () => {
  _mockReader({
    run: () =>
      response(
        queryRunResponseFactory.build({
          result_id: "stable-result",
          block: { columns: [{ name: "status", data_type: "VARCHAR" }], rows: [["paid"]] },
        }),
      ),
    handlers: [
      http.post("*/api/viewer/database/query/export/csv", () =>
        HttpResponse.json({ download_path: "/api/export/stable.csv", expires_in_seconds: 60 }),
      ),
    ],
  });
  const { container: node, unmount } = await _mountReader();
  await chooseSource(node, "demo-analytics");
  await changeInput(node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement, "SELECT status FROM orders");
  await act(async () => button(node, "Run").click());
  const observe = gridEvents.states.get("stable-result")!;
  await act(async () =>
    observe({
      sorts: [],
      filters: { status: { kind: "text", operator: "equals", value: "paid" } },
    }),
  );
  await act(async () => {
    const select = node.querySelector('[aria-label="Export Query Result"]') as HTMLSelectElement;
    select.value = "csv";
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  const link = () => node.querySelector<HTMLInputElement>('[aria-label="CSV download link"]');
  expect(link()?.value).toContain("/api/export/stable.csv");

  await act(async () =>
    observe({
      filters: { status: { value: "paid", operator: "equals", kind: "text" } },
      sorts: [],
    }),
  );
  expect(link()?.value).toContain("/api/export/stable.csv");

  await act(async () =>
    observe({
      sorts: [],
      filters: { status: { kind: "text", operator: "equals", value: "pending" } },
    }),
  );
  expect(link()).toBeNull();
  unmount();
});

it.each([false, true])("clears prior-session state when the token changes (pending=%s)", async (pending) => {
  let nextSession = false;
  let finish!: (response: Response) => void;
  const oldRun = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  _mockReader({
    launch: { resource_id: "demo-analytics", launch: { thread: null, shared_view_id: null }, initial_view: null },
    state: () => ({
      views: nextSession ? [] : [savedViewFactory.build({ name: "Private Orders" })],
      initial_view: null,
    }),
    run: () => (pending ? oldRun : response(queryRunResponseFactory.build({ result_id: "private-result" }))),
  });
  const ui = await _mountReader();
  const node = ui.container;
  await changeInput(node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement, "SELECT private_data");
  await act(async () => button(node, "Run").click());
  nextSession = true;
  try {
    await act(async () => ui.rerender(<DatabaseReader token="next-token" />));
    expect((node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement).value).toBe("");
    expect(node.textContent).not.toContain("Private Orders");
    expect(node.textContent).not.toContain("Grid private-result");
    await act(async () => finish(response(queryRunResponseFactory.build({ result_id: "late-private-result" }))));
    expect(node.textContent).not.toContain("Grid late-private-result");
  } finally {
    finish(response(queryRunResponseFactory.build()));
    ui.unmount();
  }
});

it("keeps a late Run response with the resource that started it", async () => {
  let finishRun: (result: Response) => void = () => {};
  const pendingRun = new Promise<Response>((resolve) => {
    finishRun = resolve;
  });
  _mockReader({
    resources: [
      { id: "demo-analytics", label: "Demo Analytics", kind: "postgres" },
      { id: "other-data", label: "Other Data", kind: "postgres" },
    ],
    run: () => pendingRun,
    rows: () => response({ columns: [], rows: [], start_row: 0, end_of_result: true }),
  });
  const ui = await _mountReader();
  const node = ui.container;
  await chooseSource(node, "demo-analytics");
  await changeInput(node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement, "SELECT 1");
  await act(async () => button(node, "Run").click());

  await chooseSource(node, "other-data");
  await vi.waitFor(() =>
    expect((node.querySelector('[aria-label="Database Source"]') as HTMLSelectElement).value).toBe("other-data"),
  );
  await act(async () => finishRun(response(queryRunResponseFactory.build({ result_id: "old-resource-result" }))));
  expect(node.textContent).not.toContain("Grid old-resource-result");
  await chooseSource(node, "demo-analytics");
  await vi.waitFor(() => expect(node.textContent).toContain("Grid old-resource-result"));
  ui.unmount();
});

it("keeps a late shared-view open with the resource that started it", async () => {
  const shared = savedViewFactory.build({ kind: "shared", name: "Team Orders" });
  let finishShared: (result: Response) => void = () => {};
  let requested = false;
  const pendingShared = new Promise<Response>((resolve) => {
    finishShared = resolve;
  });
  _mockReader({
    resources: [
      { id: "demo-analytics", label: "Demo Analytics", kind: "postgres" },
      { id: "other-data", label: "Other Data", kind: "postgres" },
    ],
    state: { views: [shared], initial_view: null },
    run: () => response(queryRunResponseFactory.build({ result_id: "shared-resource-result" })),
    rows: () => response({ columns: [], rows: [], start_row: 0, end_of_result: true }),
    handlers: [
      http.get("*/api/viewer/database/:resourceId/shared-views/:viewId", () => {
        requested = true;
        return pendingShared;
      }),
    ],
  });
  const ui = await _mountReader();
  const node = ui.container;
  await chooseSource(node, "demo-analytics");
  await act(async () => {
    const select = node.querySelector('select[aria-label="Saved Views"]') as HTMLSelectElement;
    select.value = `shared:${shared.id}`;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await vi.waitFor(() => expect(requested).toBe(true));

  await chooseSource(node, "other-data");
  await vi.waitFor(() =>
    expect((node.querySelector('[aria-label="Database Source"]') as HTMLSelectElement).value).toBe("other-data"),
  );
  await act(async () => finishShared(response({ source: shared.definition.source, view: shared })));
  await vi.waitFor(() => expect(button(node, "Run").disabled).toBe(false));
  expect(node.textContent).not.toContain("Grid shared-resource-result");
  await chooseSource(node, "demo-analytics");
  await vi.waitFor(() => expect(node.textContent).toContain("Grid shared-resource-result"));
  expect((node.querySelector('select[aria-label="Saved Views"]') as HTMLSelectElement).value).toBe(
    `shared:${shared.id}`,
  );
  ui.unmount();
});

it("shows StarRocks and saves its own engine with backtick-quoted table SQL", async () => {
  let savedDefinition: { version: number; source: { engine: string }; sql: string } | null = null;
  _mockReader({
    resources: [{ id: "warehouse", label: "Warehouse", kind: "starrocks" }],
    catalog: {
      database_name: "rowside_demo",
      columns: [
        {
          schema_name: "rowside_demo",
          table_name: "order`s",
          column_name: "id",
          data_type: "BIGINT",
          relation_kind: "table",
        },
      ],
    },
    run: async (request) => {
      const body = (await request.json()) as { sql: string };
      expect(body.sql).toBe("SELECT * FROM `rowside_demo`.`order``s` LIMIT 1000");
      return response(
        queryRunResponseFactory.build({
          result_id: "starrocks-result",
          block: { columns: [{ name: "id", data_type: "BIGINT" }] },
        }),
      );
    },
    handlers: [
      http.post("*/api/viewer/database/:resourceId/views", async ({ request }) => {
        const body = (await request.json()) as {
          definition: { version: number; source: { engine: string }; sql: string };
        };
        savedDefinition = body.definition;
        return HttpResponse.json({
          id: "a".repeat(32),
          kind: "private",
          name: "Orders",
          revision: 1,
          definition: body.definition,
        });
      }),
    ],
  });
  const { container: node, unmount } = await _mountReader();
  await chooseSource(node, "warehouse");
  expect(node.querySelector("h1")?.textContent).toBe("StarRocks Reader");
  expect(node.querySelector('[data-kind="schemas"]')).toBeNull();
  await useRelation(node, "order`s");
  await act(async () => button(node, "Run").click());
  await changeInput(node.querySelector('[aria-label="View Name"]') as HTMLInputElement, "Orders");
  await act(async () => button(node, "Save View").click());
  expect(savedDefinition).toMatchObject({
    version: 3,
    source: { kind: "database", resource_id: "warehouse", engine: "starrocks" },
  });
  unmount();
});

function _mockReader({
  launch = { resource_id: null, launch: { thread: null, shared_view_id: null }, initial_view: null },
  resources = [{ id: "demo-analytics", label: "Demo Analytics", kind: "postgres" }],
  catalog = { database_name: "rowside_demo", columns: [] },
  state = { views: [], initial_view: null },
  run,
  rows,
  handlers = [],
}: ReaderMocks = {}): void {
  const routes: HttpHandler[] = [
    http.get("*/api/viewer/database/launch", ({ request }) =>
      HttpResponse.json(typeof launch === "function" ? launch(request) : launch),
    ),
    http.get("*/api/viewer/database/resources", () => HttpResponse.json(resources)),
    http.get("*/api/viewer/database/:resourceId/catalog", () => HttpResponse.json(catalog)),
    http.get("*/api/viewer/database/:resourceId/state", () =>
      HttpResponse.json(typeof state === "function" ? state() : state),
    ),
  ];
  if (run) routes.push(http.post("*/api/viewer/database/query/run", ({ request }) => run(request)));
  if (rows) routes.push(http.post("*/api/viewer/database/query/rows", ({ request }) => rows(request)));
  server.use(...routes, ...handlers);
}

async function _mountReader(): Promise<RenderResult> {
  let ui!: RenderResult;
  await act(async () => {
    ui = render(<DatabaseReader token="private-token" />);
  });
  return ui;
}

function response(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
}

async function chooseSource(node: HTMLElement, id: string): Promise<void> {
  await act(async () => {
    const select = node.querySelector('[aria-label="Database Source"]') as HTMLSelectElement;
    select.value = id;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

function button(node: HTMLElement, label: string): HTMLButtonElement {
  const found = [...node.querySelectorAll("button")].find(
    (item) => item.textContent === label || item.getAttribute("aria-label") === label,
  );
  if (!found) throw new Error(`Missing button: ${label}`);
  return found;
}

async function useRelation(node: HTMLElement, name: string): Promise<void> {
  let relation = [...node.querySelectorAll<HTMLElement>('[data-kind="table"], [data-kind="view"]')].find(
    (item) => item.querySelector("span:nth-child(3)")?.textContent === name,
  );
  if (!relation) {
    const folder = node.querySelector<HTMLElement>('[data-kind="tables"]');
    if (!folder) throw new Error("Missing Tables folder");
    await act(async () => folder.click());
    relation = [...node.querySelectorAll<HTMLElement>('[data-kind="table"], [data-kind="view"]')].find(
      (item) => item.querySelector("span:nth-child(3)")?.textContent === name,
    );
  }
  if (!relation) throw new Error(`Missing relation: ${name}`);
  await act(async () => relation.click());
  await act(async () => button(node, "Use Query").click());
}

async function changeInput(input: HTMLInputElement, value: string): Promise<void> {
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
    setter?.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}
