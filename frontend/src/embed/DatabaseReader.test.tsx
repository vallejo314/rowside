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
      <button onClick={() => void onRun(sqlDraft)}>Run</button>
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
  expect(node.textContent).toContain("demo.orders");
  await act(async () => button(node, "Use Query").click());
  expect((node.querySelector('[aria-label="SQL draft"]') as HTMLInputElement).value).toContain('"demo"."orders"');
  await act(async () => button(node, "Run").click());
  expect(node.textContent).toContain("Grid result-1");
  await act(async () => {
    const select = node.querySelector('[aria-label="Result View"]') as HTMLSelectElement;
    select.value = "json";
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  expect(node.textContent).toContain("JSON result");

  await chooseSource(node, "other-data");
  expect(node.textContent).not.toContain("Grid result-1");
  await chooseSource(node, "demo-analytics");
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
  await act(async () => button(node, "Use Query").click());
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
    if (url.endsWith("/catalog")) return response({ columns: [] });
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
  await act(async () => button(node, "Use Query").click());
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
  const found = [...node.querySelectorAll("button")].find((item) => item.textContent === label);
  if (!found) throw new Error(`Missing button: ${label}`);
  return found;
}

async function changeInput(input: HTMLInputElement, value: string): Promise<void> {
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
    setter?.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}
