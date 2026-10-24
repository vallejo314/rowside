// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { DatabaseReader } from "./DatabaseReader";

const gridEvents = vi.hoisted(() => ({
  states: new Map<
    string,
    (grid: { sorts: Array<{ column: string; direction: "asc" | "desc" }>; filters: Record<string, never> }) => void
  >(),
  columns: new Map<
    string,
    (
      columns: Array<{
        column: string;
        data_type: string;
        width: number;
        flex: number | null;
        hidden: boolean;
        pinned: "left" | "right" | null;
      }>,
    ) => void
  >(),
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
    initialGridState: { sorts: unknown[]; filters: object };
    columnLayout: unknown[];
    onResultViewStateChange: (grid: {
      sorts: Array<{ column: string; direction: "asc" | "desc" }>;
      filters: Record<string, never>;
    }) => void;
    onColumnLayoutChange: (
      columns: Array<{
        column: string;
        data_type: string;
        width: number;
        flex: number | null;
        hidden: boolean;
        pinned: "left" | "right" | null;
      }>,
    ) => void;
  }) => {
    gridEvents.states.set(resultId, onResultViewStateChange);
    gridEvents.columns.set(resultId, onColumnLayoutChange);
    return (
      <div data-result-id={resultId}>
        Grid {resultId} {JSON.stringify(initialGridState)} {columnLayout.length}
      </div>
    );
  },
}));
vi.mock("../grid/gridSetup", () => ({ viewerTheme: {} }));
vi.mock("../json/JsonResultView", () => ({ JsonResultView: () => <div>JSON result</div> }));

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
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

it.each([
  ["valid", 200],
  ["expired", 410],
  ["denied", 404],
  ["session expired", 401],
])("checks a %s result when switching back without rerunning SQL", async (_label, status) => {
  let runs = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/database/launch"))
        return response({ resource_id: null, launch: { thread: null, shared_view_id: null }, initial_view: null });
      if (url.endsWith("/resources"))
        return response([
          { id: "demo-analytics", label: "Demo Analytics", kind: "postgres" },
          { id: "other-data", label: "Other Data", kind: "postgres" },
        ]);
      if (url.endsWith("/catalog"))
        return response({
          database_name: "rowside_demo",
          columns: [
            {
              schema_name: "demo",
              table_name: "orders",
              column_name: "id",
              data_type: "integer",
              relation_kind: "table",
            },
          ],
        });
      if (url.endsWith("/state")) return response({ views: [], initial_view: null });
      if (url.endsWith("/rows")) {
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
      }
      if (url.endsWith("/run")) {
        runs++;
        const body = JSON.parse(String(init?.body)) as { resource_id: string; sql: string };
        expect(body).toMatchObject({ resource_id: "demo-analytics", sql: 'SELECT * FROM "demo"."orders" LIMIT 1000' });
        return response({
          result_id: "result-1",
          block: { columns: [{ name: "id", data_type: "INTEGER" }], rows: [[1]], start_row: 0, end_of_result: true },
        });
      }
      throw new Error(`Unexpected request: ${url}`);
    }),
  );
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () => root.render(<DatabaseReader token="private-token" />));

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
  await act(async () => root.unmount());
});

it("opens the explorer as a narrow drawer and quotes a selected relation without running it", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query.includes("max-width: 64rem"),
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  const fetcher = vi.fn(async (url: string) => {
    if (url.endsWith("/database/launch"))
      return response({ resource_id: null, launch: { thread: null, shared_view_id: null }, initial_view: null });
    if (url.endsWith("/resources"))
      return response([{ id: "demo-analytics", label: "Demo Analytics", kind: "postgres" }]);
    if (url.endsWith("/catalog"))
      return response({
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
      });
    if (url.endsWith("/state")) return response({ views: [], initial_view: null });
    throw new Error(`Unexpected request: ${url}`);
  });
  vi.stubGlobal("fetch", fetcher);
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () => root.render(<DatabaseReader token="private-token" />));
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
  expect(fetcher.mock.calls.some(([url]) => url.endsWith("/run"))).toBe(false);
  await act(async () => root.unmount());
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
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.endsWith("/database/launch"))
        return response({ resource_id: null, launch: { thread: null, shared_view_id: null }, initial_view: null });
      if (url.endsWith("/resources"))
        return response([{ id: "demo-analytics", label: "Demo Analytics", kind: "postgres" }]);
      if (url.endsWith("/catalog"))
        return response({
          database_name: "rowside_demo",
          columns: [
            {
              schema_name: "demo",
              table_name: "orders",
              column_name: "id",
              data_type: "integer",
              relation_kind: "table",
            },
          ],
        });
      if (url.endsWith("/state")) return response({ views: [] });
      throw new Error(`Unexpected request: ${url}`);
    }),
  );
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () => root.render(<DatabaseReader token="private-token" />));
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
  await act(async () => root.unmount());
});

it("ignores grid callbacks from a result replaced by a newer Run", async () => {
  let runs = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.endsWith("/database/launch"))
        return response({ resource_id: null, launch: { thread: null, shared_view_id: null }, initial_view: null });
      if (url.endsWith("/resources"))
        return response([{ id: "demo-analytics", label: "Demo Analytics", kind: "postgres" }]);
      if (url.endsWith("/catalog"))
        return response({
          database_name: "rowside_demo",
          columns: [
            {
              schema_name: "demo",
              table_name: "orders",
              column_name: "id",
              data_type: "integer",
              relation_kind: "table",
            },
          ],
        });
      if (url.endsWith("/state")) return response({ views: [] });
      if (url.endsWith("/run"))
        return response({
          result_id: `result-${++runs}`,
          block: { columns: [{ name: "id", data_type: "INTEGER" }], rows: [[1]], start_row: 0, end_of_result: true },
        });
      throw new Error(`Unexpected request: ${url}`);
    }),
  );
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () => root.render(<DatabaseReader token="private-token" />));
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
  await act(async () => root.unmount());
});

it("opens a shared Item with its saved filters on the first Run", async () => {
  const definition = {
    version: 2,
    source: { kind: "database", resource_id: "demo-analytics" },
    sql: "SELECT status FROM demo.orders",
    grid: {
      sorts: [{ column: "status", direction: "asc" }],
      filters: { status: { kind: "text", operator: "equals", value: "paid" } },
    },
    columns: [],
    result_view: "table",
  };
  const view = { kind: "shared", id: "a".repeat(32), name: "Paid Orders", revision: 1, definition };
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith("/database/launch"))
      return response({
        resource_id: "demo-analytics",
        launch: { thread: { channel_id: "C1", thread_ts: "123.456" }, shared_view_id: view.id },
        initial_view: { source: definition.source, view },
      });
    if (url.endsWith("/resources"))
      return response([{ id: "demo-analytics", label: "Demo Analytics", kind: "postgres" }]);
    if (url.endsWith("/catalog")) return response({ database_name: "rowside_demo", columns: [] });
    if (url.endsWith("/state")) return response({ views: [view], initial_view: null });
    if (url.endsWith("/run")) {
      expect(JSON.parse(String(init?.body))).toMatchObject({
        resource_id: "demo-analytics",
        sql: definition.sql,
        sorts: definition.grid.sorts,
        filters: definition.grid.filters,
      });
      return response({
        result_id: "saved-result",
        block: {
          columns: [{ name: "status", data_type: "VARCHAR" }],
          rows: [["paid"]],
          start_row: 0,
          end_of_result: true,
        },
      });
    }
    throw new Error(`Unexpected request: ${url}`);
  });
  vi.stubGlobal("fetch", fetcher);
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () => root.render(<DatabaseReader token="private-token" />));
  expect(node.textContent).toContain("Grid saved-result");
  expect((node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement).value).toBe(definition.sql);
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith("/run"))).toHaveLength(1);
  await act(async () => root.unmount());
});

it("shows a placeholder until an initial shared view and its result are ready", async () => {
  const view = {
    kind: "shared",
    id: "a".repeat(32),
    name: "Paid Orders",
    revision: 1,
    definition: {
      version: 2,
      source: { kind: "database", resource_id: "demo-analytics" },
      sql: "SELECT status FROM demo.orders",
      grid: { sorts: [], filters: {} },
      columns: [],
      result_view: "table",
    },
  };
  let finishRun: (result: Response) => void = () => {};
  const run = new Promise<Response>((resolve) => {
    finishRun = resolve;
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.endsWith("/database/launch"))
        return response({
          resource_id: "demo-analytics",
          launch: { thread: null, shared_view_id: view.id },
          initial_view: { source: view.definition.source, view },
        });
      if (url.endsWith("/resources"))
        return response([{ id: "demo-analytics", label: "Demo Analytics", kind: "postgres" }]);
      if (url.endsWith("/catalog"))
        return response({
          database_name: "rowside_demo",
          columns: [
            {
              schema_name: "demo",
              table_name: "orders",
              column_name: "id",
              data_type: "integer",
              relation_kind: "table",
            },
          ],
        });
      if (url.endsWith("/state")) return response({ views: [view], initial_view: null });
      if (url.endsWith("/run")) return run;
      throw new Error(`Unexpected request: ${url}`);
    }),
  );
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () => root.render(<DatabaseReader token="private-token" />));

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
      response({
        result_id: "paid-result",
        block: {
          columns: [{ name: "status", data_type: "VARCHAR" }],
          rows: [["paid"]],
          start_row: 0,
          end_of_result: true,
        },
      }),
    ),
  );
  expect((node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement).value).toBe(view.definition.sql);
  expect(node.textContent).toContain("Grid paid-result");
  expect(node.textContent).not.toContain("Opening Paid Orders…");
  await act(async () => root.unmount());
});

it("identifies the older export when a new query exceeds the row limit", async () => {
  let runs = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.endsWith("/database/launch"))
        return response({ resource_id: null, launch: { thread: null, shared_view_id: null }, initial_view: null });
      if (url.endsWith("/resources"))
        return response([{ id: "demo-analytics", label: "Demo Analytics", kind: "postgres" }]);
      if (url.endsWith("/catalog")) return response({ database_name: "rowside_demo", columns: [] });
      if (url.endsWith("/state")) return response({ views: [], initial_view: null });
      if (url.endsWith("/run")) {
        if (++runs === 1)
          return response({
            result_id: "old-result",
            block: { columns: [{ name: "id", data_type: "INTEGER" }], rows: [[1]], start_row: 0, end_of_result: true },
          });
        return new Response(
          JSON.stringify({
            detail: {
              code: "result_too_large",
              message: "Query returns more than 10,000 rows. Add WHERE or LIMIT to run and export a smaller result.",
            },
          }),
          { status: 413 },
        );
      }
      throw new Error(`Unexpected request: ${url}`);
    }),
  );
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () => root.render(<DatabaseReader token="private-token" />));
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
  await act(async () => root.unmount());
});

it("keeps the previous query and result while another saved view opens or fails", async () => {
  const view = {
    kind: "private",
    id: "b".repeat(32),
    name: "Paid Orders",
    revision: 1,
    definition: {
      version: 2,
      source: { kind: "database", resource_id: "demo-analytics" },
      sql: "SELECT status FROM demo.orders",
      grid: { sorts: [], filters: {} },
      columns: [],
      result_view: "table",
    },
  };
  let failRun: (cause: Error) => void = () => {};
  const failingRun = new Promise<Response>((_, reject) => {
    failRun = reject;
  });
  let finishRetry: (result: Response) => void = () => {};
  const retryRun = new Promise<Response>((resolve) => {
    finishRetry = resolve;
  });
  let runs = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.endsWith("/database/launch"))
        return response({ resource_id: null, launch: { thread: null, shared_view_id: null }, initial_view: null });
      if (url.endsWith("/resources"))
        return response([{ id: "demo-analytics", label: "Demo Analytics", kind: "postgres" }]);
      if (url.endsWith("/catalog"))
        return response({
          database_name: "rowside_demo",
          columns: [
            {
              schema_name: "demo",
              table_name: "orders",
              column_name: "id",
              data_type: "integer",
              relation_kind: "table",
            },
          ],
        });
      if (url.endsWith("/state")) return response({ views: [view], initial_view: null });
      if (url.endsWith("/run")) {
        if (++runs === 1)
          return response({
            result_id: "old-result",
            block: { columns: [{ name: "id", data_type: "INTEGER" }], rows: [[1]], start_row: 0, end_of_result: true },
          });
        return runs === 2 ? failingRun : retryRun;
      }
      throw new Error(`Unexpected request: ${url}`);
    }),
  );
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () => root.render(<DatabaseReader token="private-token" />));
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
      response({
        result_id: "new-result",
        block: {
          columns: [{ name: "status", data_type: "VARCHAR" }],
          rows: [["paid"]],
          start_row: 0,
          end_of_result: true,
        },
      }),
    ),
  );
  expect((node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement).value).toBe(view.definition.sql);
  expect(node.textContent).toContain("Grid new-result");
  expect(node.textContent).not.toContain("Grid old-result");
  expect(button(node, "Use Query").disabled).toBe(false);
  await act(async () => root.unmount());
});

it("saves successful SQL and shares it from the verified Slack thread", async () => {
  let runs = 0;
  let savedSql = "";
  let sharingOperation = "";
  let views: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/database/launch"))
        return response({
          resource_id: null,
          launch: { thread: { channel_id: "C1", thread_ts: "123.456" }, shared_view_id: null },
          initial_view: null,
        });
      if (url.endsWith("/resources"))
        return response([{ id: "demo-analytics", label: "Demo Analytics", kind: "postgres" }]);
      if (url.endsWith("/catalog"))
        return response({
          database_name: "rowside_demo",
          columns: [
            {
              schema_name: "demo",
              table_name: "orders",
              column_name: "id",
              data_type: "integer",
              relation_kind: "table",
            },
          ],
        });
      if (url.endsWith("/state")) return response({ views, initial_view: null });
      if (url.endsWith("/run"))
        return response({
          result_id: `result-${++runs}`,
          block: { columns: [{ name: "id", data_type: "INTEGER" }], rows: [[1]], start_row: 0, end_of_result: true },
        });
      if (url.endsWith("/views/share")) {
        const body = JSON.parse(String(init?.body)) as { operation_id: string; private_view_id: string };
        sharingOperation = body.operation_id;
        expect(body.private_view_id).toBe("b".repeat(32));
        const shared = {
          id: "c".repeat(32),
          kind: "shared",
          name: "Orders",
          revision: 1,
          definition: (views[0] as { definition: unknown }).definition,
        };
        views = [...views, shared];
        return response(shared);
      }
      if (url.endsWith("/views")) {
        const body = JSON.parse(String(init?.body)) as { name: string; definition: { sql: string } };
        savedSql = body.definition.sql;
        const view = { id: "b".repeat(32), kind: "private", name: body.name, revision: 1, definition: body.definition };
        views = [view];
        return response(view);
      }
      throw new Error(`Unexpected request: ${url}`);
    }),
  );
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () => root.render(<DatabaseReader token="private-token" />));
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
  await act(async () => root.unmount());
});

it("shows StarRocks and saves its own engine with backtick-quoted table SQL", async () => {
  let savedDefinition: { version: number; source: { engine: string }; sql: string } | null = null;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/database/launch"))
        return response({ resource_id: null, launch: { thread: null, shared_view_id: null }, initial_view: null });
      if (url.endsWith("/resources")) return response([{ id: "warehouse", label: "Warehouse", kind: "starrocks" }]);
      if (url.endsWith("/catalog"))
        return response({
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
        });
      if (url.endsWith("/state")) return response({ views: [], initial_view: null });
      if (url.endsWith("/run")) {
        const body = JSON.parse(String(init?.body)) as { sql: string };
        expect(body.sql).toBe("SELECT * FROM `rowside_demo`.`order``s` LIMIT 1000");
        return response({
          result_id: "starrocks-result",
          block: { columns: [{ name: "id", data_type: "BIGINT" }], rows: [[1]], start_row: 0, end_of_result: true },
        });
      }
      if (url.endsWith("/views")) {
        const body = JSON.parse(String(init?.body)) as {
          definition: { version: number; source: { engine: string }; sql: string };
        };
        savedDefinition = body.definition;
        return response({
          id: "a".repeat(32),
          kind: "private",
          name: "Orders",
          revision: 1,
          definition: body.definition,
        });
      }
      throw new Error(`Unexpected request: ${url}`);
    }),
  );
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () => root.render(<DatabaseReader token="private-token" />));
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
  await act(async () => root.unmount());
});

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
