import { StrictMode } from "react";
import { getGridApi } from "ag-grid-community";
import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, beforeEach, expect, inject, it, onTestFinished } from "vitest";
import { commands, page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import type { QueryRunBody, QueryRowsRequest, QueryRowBlock } from "../api/types";
import { queryRunResponseFactory } from "../api/testFactories";
import { EXPIRED_RESULT_MESSAGE } from "../api/responses";
import type { DatabaseCatalog } from "../database/types";
import type { DatabaseLaunch, DatabaseReadingPosition } from "../database/types";
import { readJsonPosition } from "../json/useJsonPosition";
import { databaseSavedViewFactory } from "../database/testFactories";
import { mobileViewport } from "../../test-support/mobile/viewport";
import { DatabaseReader } from "./DatabaseReader";
import { createDatabaseRecovery, recoveryRevision } from "./databaseRecovery";
import "@mantine/core/styles.css";
import "../styles.css";

type DatabaseRun = QueryRunBody & { resource_id: string };
type DatabaseRows = QueryRowsRequest & { resource_id: string };

const worker = setupWorker();
const PRIMARY = "mobile-analytics";
const OTHER = "archive-analytics";
const TOKEN = "synthetic-mobile-database";

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
beforeEach(async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
});
afterEach(() => worker.resetHandlers());
afterAll(() => worker.stop());

it.each(["table", "json"] as const)("resumes the %s bookmark through a fresh database grant", async (mode) => {
  const scope = { team_id: "T-POSITION", user_id: "U-POSITION" };
  const resource = { id: PRIMARY, label: "Mobile Analytics", kind: "postgres" } as const;
  const launch: DatabaseLaunch = {
    resource_id: null,
    initial_view: null,
    launch: { thread: null, message: { channel_id: "C-READING", message_ts: "11.000" }, shared_view_id: null },
  };
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const firstLease = { reference: "a".repeat(64), expires_at };
  const nextLease = { reference: "b".repeat(64), expires_at };
  const original = createDatabaseRecovery(scope, launch, firstLease)!;
  const next = createDatabaseRecovery(scope, launch, nextLease)!;
  onTestFinished(() => {
    for (const key of Object.keys(localStorage)) if (key.includes(scope.team_id)) localStorage.removeItem(key);
  });
  const execution = recoveryRevision();
  const sql = "SELECT id, note FROM reports";
  original.writeSelection({ revision: execution, value: resource });
  original.writeDraft(resource, { revision: execution, value: "SELECT unfinished WHERE" });
  original.writeResult(resource, {
    revision: execution,
    value: {
      execution,
      definition: {
        sql,
        mode,
        grid: { sorts: [], filters: {} },
        columns: [],
        pagePosition: 1,
        tablePosition: { row: 80, column: "detail_7" },
        jsonPosition: { row: 32, offset: 0.35 },
      },
    },
  });
  const runs: DatabaseRun[] = [];
  const jsonReads: DatabaseRows[] = [];
  worker.use(
    http.get("/api/viewer/database/launch", () => HttpResponse.json(launch)),
    http.get("/api/viewer/database/resources", () => HttpResponse.json([resource])),
    http.get("/api/viewer/database/:resource/catalog", () => HttpResponse.json({ columns: [] })),
    http.get("/api/viewer/database/:resource/state", () => HttpResponse.json({ views: [], initial_view: null })),
    http.post("/api/viewer/database/query/run", async ({ request }) => {
      const body = (await request.json()) as DatabaseRun;
      runs.push(body);
      return HttpResponse.json({ result_id: String(runs.length).repeat(32), block: _readingRows(body) });
    }),
    http.post("/api/viewer/database/query/rows", async ({ request }) =>
      HttpResponse.json(_readingRows((await request.json()) as DatabaseRows)),
    ),
    http.post("/api/viewer/database/query/json", async ({ request }) => {
      const body = (await request.json()) as DatabaseRows;
      jsonReads.push(body);
      return HttpResponse.json({
        start_row: body.start_row,
        end_of_result: body.end_row >= 240,
        records: Array.from({ length: Math.min(240, body.end_row) - body.start_row }, (_, index) =>
          JSON.stringify({
            id: index + body.start_row,
            note: "Long reading fixture ".repeat(30),
            description: "Another long field ".repeat(30),
          }),
        ),
      });
    }),
  );

  const first = await render(
    <StrictMode>
      <DatabaseReader token="first" scope={scope} recovery={firstLease} />
    </StrictMode>,
  );
  const resume = page.getByRole("button", { name: "Resume Result", exact: true });
  await expect.element(resume).toBeEnabled();
  const queryBottom = document.querySelector(".viewer__query")!.getBoundingClientRect().bottom;
  const viewerGap = parseFloat(getComputedStyle(document.documentElement).fontSize);
  expect(resume.element().getBoundingClientRect().top - queryBottom).toBeCloseTo(viewerGap);
  expect(runs).toHaveLength(0);
  await commands.mobileTap(resume.selector);
  await _expectReadingPosition(mode, original.readResult(resource)!.value.definition!);
  const scroller = document.querySelector<HTMLElement>(mode === "json" ? ".viewer__json-scroll" : ".ag-grid-viewport")!;
  await commands.mobilePan(page.elementLocator(scroller).selector, { x: 0, y: 500 });
  const bookmark = () => original.readResult(resource)?.value.definition;
  await expect
    .poll(() => {
      if (mode === "table") return (bookmark()?.tablePosition?.row ?? 0) > 80;
      const position = bookmark()?.jsonPosition;
      return Boolean(position && (position.row > 32 || (position.row === 32 && position.offset > 0.36)));
    })
    .toBe(true);
  const saved = bookmark()!;
  const firstJsonReads = jsonReads.length;
  await first.unmount();

  await mobileViewport(900, 375);
  const reopened = await render(<DatabaseReader token="next" scope={scope} recovery={nextLease} />);
  try {
    await expect.element(resume).toBeEnabled();
    expect(runs).toHaveLength(1);
    await commands.mobileTap(resume.selector);
    await _expectReadingPosition(mode, saved);
    expect(runs.map((request) => request.sql)).toEqual([sql, sql]);
    expect(runs[1].start_row).toBe(Math.floor(saved.tablePosition!.row / 50) * 50);
    if (mode === "json")
      expect(jsonReads[firstJsonReads].start_row).toBe(Math.floor(saved.jsonPosition!.row / 25) * 25);
    expect(next.readDraft(resource)?.value).toBe("SELECT unfinished WHERE");
    expect(next.readResult(resource)?.value.definition).toEqual(saved);
    const main = document.querySelector<HTMLElement>("main.viewer")!;
    await expect.poll(() => main.scrollTop / (main.scrollHeight - main.clientHeight)).toBeGreaterThan(0.98);
  } finally {
    await reopened.unmount();
  }
});

it("puts Choose a Source beside Controls before a database is selected", async () => {
  worker.use(
    http.get("/api/viewer/database/launch", () =>
      HttpResponse.json({ resource_id: null, launch: { thread: null, shared_view_id: null }, initial_view: null }),
    ),
    http.get("/api/viewer/database/resources", () =>
      HttpResponse.json([{ id: PRIMARY, label: "Mobile Analytics", kind: "postgres" }]),
    ),
  );
  await render(<DatabaseReader token={TOKEN} />);
  const heading = page.getByRole("heading", { name: "Choose a Source" });
  const controls = page.getByRole("button", { name: "Controls", exact: true });
  await expect.element(heading).toBeVisible();
  const title = heading.element().getBoundingClientRect();
  const button = controls.element().getBoundingClientRect();
  expect(title.right).toBeLessThan(button.left);
  expect(title.top + title.height / 2).toBeCloseTo(button.top + button.height / 2, 0);
  expect(page.getByRole("button", { name: "Browse DB", exact: true }).query()).toBeNull();
});

it("retries a saved launch and schema, then prepares an explorer query without running it", async () => {
  const fixture = await _openDatabase({ retry: true });
  await expect.element(page.getByRole("alert")).toMatchTextContent(/Fixture saved query failed\./);
  const initialLaunches = fixture.launches();
  await mobileViewport(900, 375);
  await _controls();
  await commands.mobileTap(page.getByRole("button", { name: "Retry Saved View", exact: true }).selector);
  await expect.element(page.getByRole("button", { name: "Close Controls", exact: true })).toBeEnabled();
  await _closeControls();
  await expect.element(page.getByRole("gridcell", { name: "3", exact: true })).toBeVisible();
  const editor = page.getByRole("textbox", { name: "SQL query", exact: true });
  await expect.element(editor).toHaveTextContent("SELECT 3 AS id FROM demo.orders");
  expect(fixture.runs.map((run) => run.sql)).toEqual([fixture.view.definition.sql, "SELECT 3 AS id FROM demo.orders"]);
  expect(fixture.launches()).toBe(initialLaunches + 1);
  await commands.mobileTap(page.getByRole("button", { name: "Browse DB", exact: true }).selector);
  const dialog = page.getByRole("dialog", { name: "Database Explorer", exact: true });
  await expect.element(dialog.getByRole("alert")).toHaveTextContent("Fixture schema unavailable.");
  await commands.mobileTap(dialog.getByRole("button", { name: "Retry Schema", exact: true }).selector);
  const search = dialog.getByRole("textbox", { name: "Search Database", exact: true });
  await expect.element(search).toBeVisible();
  await search.fill("orders");
  await commands.mobileTap(dialog.getByRole("button", { name: "Expand All", exact: true }).selector);
  await expect.poll(() => document.querySelector<HTMLElement>('[data-kind="table"]')).not.toBeNull();
  const table = document.querySelector<HTMLElement>('[data-kind="table"]')!;
  await commands.mobileTap(page.elementLocator(table).selector);
  await commands.mobileTap(dialog.getByRole("button", { name: "Use Query", exact: true }).selector);
  await expect.element(dialog).not.toBeInTheDocument();
  await expect.element(editor).toHaveTextContent('SELECT * FROM "demo"."orders" LIMIT 1000');
  await mobileViewport(1280, 800);
  await expect.element(page.getByRole("textbox", { name: "Search Database", exact: true })).toHaveValue("orders");
  expect(fixture.runs).toHaveLength(2);
  expect(fixture.catalogs()).toBe(2);
  expect(page.getByRole("alert").query()).toBeNull();
});

it("keeps Explorer closed when switching sources after access is lost during a refresh", async () => {
  await _openDatabase();
  const browse = page.getByRole("button", { name: "Browse DB", exact: true });
  await commands.mobileTap(browse.selector);
  const refresh = page.getByRole("button", { name: "Refresh Schema" });
  await expect.element(refresh).toBeEnabled();
  worker.use(
    http.get(`/api/viewer/database/${PRIMARY}/catalog`, () =>
      HttpResponse.json({ detail: "Database resource is unavailable" }, { status: 404 }),
    ),
    http.get("/api/viewer/database/resources", () =>
      HttpResponse.json([{ id: OTHER, label: "Archive Analytics", kind: "postgres" }]),
    ),
  );
  await commands.mobileTap(refresh.selector);
  await expect.element(page.getByRole("heading", { name: "Choose a Source" })).toBeVisible();
  await _controls();
  await commands.mobileTap(page.getByText("Source", { exact: true }).selector);
  await commands.mobileTap(page.getByRole("option", { name: "Archive Analytics" }).selector);
  await expect.element(browse).toHaveAttribute("aria-expanded", "false");
  await expect.element(page.getByRole("dialog", { name: "Controls" })).toBeVisible();
  await _closeControls();
  await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
  await commands.mobileTap(browse.selector);
  await expect.element(page.getByRole("dialog", { name: "Database Explorer" })).toMatchTextContent(/Archive Analytics/);
});

it.each([200, 410])("checks a cached resource with %s and retains each database's draft and result", async (status) => {
  const fixture = await _openDatabase();
  await expect.element(page.getByRole("gridcell", { name: "1", exact: true })).toBeVisible();
  const editor = page.getByRole("textbox", { name: "SQL query", exact: true });
  await _editDraft(editor, "SELECT 7 AS id FROM demo.orders");
  await _controls();
  await page.getByRole("textbox", { name: "View Name", exact: true }).fill("Primary name draft");
  const source = page.getByRole("combobox", { name: "Database Source", exact: true });
  const theme = page.getByRole("combobox", { name: "Theme", exact: true });
  await commands.mobileTap(page.getByText("Theme", { exact: true }).selector);
  await commands.mobileTap(page.getByRole("option", { name: "Light", exact: true }).selector);
  await expect.element(theme).toHaveValue("Light");
  await commands.mobileTap(page.getByText("Source", { exact: true }).selector);
  await commands.mobileTap(page.getByRole("option", { name: "Archive Analytics", exact: true }).selector);
  await page.getByRole("textbox", { name: "View Name", exact: true }).fill("Archive name draft");
  await _closeControls();
  await _editDraft(editor, "SELECT 2 AS id FROM demo.orders");
  await commands.mobileTap(page.getByRole("button", { name: "Run", exact: true }).selector);
  await expect.element(page.getByRole("gridcell", { name: "2", exact: true })).toBeVisible();
  const pending = _deferred();
  const checks: DatabaseRows[] = [];
  worker.use(
    http.post("/api/viewer/database/query/rows", async ({ request }) => {
      const body = (await request.json()) as DatabaseRows;
      checks.push(body);
      expect(body.start_row).toBe(0);
      expect(body.end_row).toBe(1);
      if (body.resource_id === PRIMARY) {
        await pending.promise;
        if (status === 410) return HttpResponse.json({ detail: "Fixture snapshot expired" }, { status });
      }
      return HttpResponse.json({ ...fixture.result.block, rows: [[body.resource_id === PRIMARY ? 1 : 2]] });
    }),
  );
  try {
    await _controls();
    await commands.mobileTap(source.selector);
    await commands.mobileTap(page.getByRole("option", { name: "Mobile Analytics", exact: true }).selector);
    await _closeControls();
    await expect.element(page.getByText("Checking saved result…", { exact: true })).toBeVisible();
    await mobileViewport(900, 375);
    pending.resolve();
    await expect.element(editor).toHaveTextContent("SELECT 7 AS id FROM demo.orders");
    if (status === 410) {
      await expect.element(page.getByRole("alert")).toHaveTextContent(EXPIRED_RESULT_MESSAGE);
      expect(page.getByRole("grid", { name: "" }).query()).toBeNull();
      expect(fixture.runs.filter((run) => run.resource_id === PRIMARY)).toHaveLength(1);
      await commands.mobileTap(page.getByRole("button", { name: "Run", exact: true }).selector);
      await expect.element(page.getByRole("gridcell", { name: "7", exact: true })).toBeVisible();
    } else {
      await expect.element(page.getByRole("gridcell", { name: "1", exact: true })).toBeVisible();
    }
    await _controls();
    await expect
      .element(page.getByRole("textbox", { name: "View Name", exact: true }))
      .toHaveValue("Primary name draft");
    await commands.mobileTap(source.selector);
    await commands.mobileTap(page.getByRole("option", { name: "Archive Analytics", exact: true }).selector);
    await _closeControls();
    await expect.element(page.getByRole("gridcell", { name: "2", exact: true })).toBeVisible();
    await expect.element(editor).toHaveTextContent("SELECT 2 AS id FROM demo.orders");
    await _controls();
    await expect
      .element(page.getByRole("textbox", { name: "View Name", exact: true }))
      .toHaveValue("Archive name draft");
    await _closeControls();
    expect(checks.map((check) => [check.resource_id, check.result_id])).toEqual([
      [PRIMARY, "d".repeat(32)],
      [OTHER, "e".repeat(32)],
    ]);
    expect(fixture.runs.filter((run) => run.resource_id === PRIMARY).map((run) => run.sql)).toEqual(
      status === 410 ? [fixture.view.definition.sql, "SELECT 7 AS id FROM demo.orders"] : [fixture.view.definition.sql],
    );
    expect(fixture.runs.filter((run) => run.resource_id === OTHER).map((run) => run.sql)).toEqual([
      "SELECT 2 AS id FROM demo.orders",
    ]);
    expect(page.getByRole("alert").query()).toBeNull();
  } finally {
    pending.resolve();
  }
});

it("opens Saved Views, Result View, and Export pickers in-page with touch and supports repeat exports", async () => {
  const privateView = databaseSavedViewFactory.build({
    id: "p".repeat(32),
    kind: "private",
    name: "Saved Database Orders",
    definition: {
      source: { resource_id: PRIMARY },
      sql: "SELECT 9 AS id FROM demo.orders",
    },
  });
  const fixture = await _openDatabase({ extraViews: [privateView] });
  const exports: string[] = [];
  worker.use(
    http.post("/api/viewer/database/query/json", () =>
      HttpResponse.json({ records: ['{"id":1}'], start_row: 0, end_of_result: true }),
    ),
    http.post("/api/viewer/database/query/export/:format", ({ params }) => {
      const format = String(params.format);
      exports.push(format);
      return HttpResponse.json({
        download_path: `/api/export/db-${exports.length}.${format}`,
        expires_in_seconds: 60,
      });
    }),
  );
  await expect.element(page.getByRole("gridcell", { name: "1", exact: true })).toBeVisible();
  await _controls();

  const savedViews = page.getByRole("combobox", { name: "Saved Views", exact: true });
  const resultView = page.getByRole("combobox", { name: "Result View", exact: true });
  const exportControl = page.getByRole("combobox", { name: "Export Query Result", exact: true });
  for (const control of [savedViews, resultView, exportControl]) {
    expect(control.element().getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
  }
  await expect.element(savedViews).toHaveValue("Saved Database Orders");
  await commands.mobileTap(page.getByText("Saved Views", { exact: true }).selector);
  const newView = page.getByRole("option", { name: "New View", exact: true });
  await expect.element(newView).toBeVisible();
  expect(newView.element().getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
  await commands.mobileTap(newView.selector);
  await expect.element(savedViews).toHaveValue("New View");
  await commands.mobileTap(savedViews.selector);
  const privateOption = page.elementLocator(
    document.querySelector<HTMLElement>(`[role="option"][value="private:${privateView.id}"]`)!,
  );
  await expect.element(privateOption).toBeVisible();
  await commands.mobileTap(privateOption.selector);
  await expect.poll(() => fixture.runs.at(-1)?.sql).toBe(privateView.definition.sql);
  await expect.element(savedViews).toHaveValue("Saved Database Orders");

  await expect.element(resultView).toHaveValue("Table");
  await commands.mobileTap(page.getByText("View", { exact: true }).selector);
  const jsonOption = page.getByRole("option", { name: "JSON", exact: true });
  await expect.element(jsonOption).toBeVisible();
  expect(jsonOption.element().getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
  await commands.mobileTap(jsonOption.selector);
  await expect.element(resultView).toHaveValue("JSON");

  await commands.mobileTap(page.getByText("Export", { exact: true }).selector);
  const csvOption = page.getByRole("option", { name: "CSV", exact: true });
  await expect.element(csvOption).toBeVisible();
  expect(csvOption.element().getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
  await commands.mobileTap(csvOption.selector);
  await expect.element(page.getByRole("textbox", { name: "CSV download link", exact: true })).toBeVisible();

  await commands.mobileTap(exportControl.selector);
  await commands.mobileTap(page.getByRole("option", { name: "CSV", exact: true }).selector);
  await expect.poll(() => exports).toEqual(["csv", "csv"]);
  await _closeControls();
  await expect.element(page.getByRole("region", { name: "SQL result as JSON", exact: true })).toBeVisible();
  expect(page.getByRole("alert").query()).toBeNull();
});

async function _openDatabase({
  retry = false,
  extraViews = [],
}: {
  retry?: boolean;
  extraViews?: ReturnType<typeof databaseSavedViewFactory.build>[];
} = {}) {
  const view = databaseSavedViewFactory.build({
    kind: "shared",
    name: "Saved Database Orders",
    definition: {
      source: { resource_id: PRIMARY },
      sql: "SELECT 1 AS id FROM demo.orders",
    },
  });
  const result = queryRunResponseFactory.build({ result_id: "d".repeat(32) });
  const catalog: DatabaseCatalog = {
    database_name: "mobile_analytics",
    columns: result.block.columns.map((column) => ({
      schema_name: "demo",
      table_name: "orders",
      column_name: column.name,
      data_type: column.data_type,
      relation_kind: "table",
    })),
  };
  const runs: DatabaseRun[] = [];
  let launches = 0;
  let catalogs = 0;
  const observe = ({ request }: { request: Request }) => {
    if (new URL(request.url).pathname.startsWith("/api/viewer/database/"))
      expect(request.headers.get("Authorization")).toBe(`Bearer ${TOKEN}`);
  };
  worker.events.on("request:start", observe);
  onTestFinished(() => worker.events.removeListener("request:start", observe));
  worker.use(
    http.get("/api/viewer/database/launch", () => {
      launches++;
      const current =
        retry && runs.length > 0
          ? { ...view, revision: 2, definition: { ...view.definition, sql: "SELECT 3 AS id FROM demo.orders" } }
          : view;
      return HttpResponse.json({
        resource_id: PRIMARY,
        launch: { thread: null, shared_view_id: view.id },
        initial_view: { source: current.definition.source, view: current },
      });
    }),
    http.get("/api/viewer/database/resources", () =>
      HttpResponse.json([
        { id: PRIMARY, label: "Mobile Analytics", kind: "postgres" },
        { id: OTHER, label: "Archive Analytics", kind: "postgres" },
      ]),
    ),
    http.get("/api/viewer/database/:resource/catalog", () => {
      catalogs++;
      return retry && catalogs === 1
        ? HttpResponse.json({ detail: "Fixture schema unavailable." }, { status: 503 })
        : HttpResponse.json(catalog);
    }),
    http.get("/api/viewer/database/:resource/state", ({ params }) =>
      HttpResponse.json({ views: params.resource === PRIMARY ? [...extraViews, view] : [], initial_view: null }),
    ),
    http.post("/api/viewer/database/query/run", async ({ request }) => {
      const body = (await request.json()) as DatabaseRun;
      runs.push(body);
      if (retry && runs.length === 1)
        return HttpResponse.json({ detail: "Fixture saved query failed." }, { status: 503 });
      const secondPrimary = runs.filter((run) => run.resource_id === PRIMARY).length > 1;
      const value = body.resource_id === OTHER ? 2 : secondPrimary ? (retry ? 3 : 7) : 1;
      return HttpResponse.json({
        ...result,
        result_id: value === 1 ? "d".repeat(32) : value === 2 ? "e".repeat(32) : "f".repeat(32),
        block: { ...result.block, rows: [[value]] },
      });
    }),
  );
  await render(
    <StrictMode>
      <DatabaseReader token={TOKEN} />
    </StrictMode>,
  );
  return { view, result, runs, launches: () => launches, catalogs: () => catalogs };
}

async function _controls(): Promise<void> {
  await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
}

function _readingRows({ start_row, end_row }: { start_row: number; end_row: number }): QueryRowBlock {
  const columns = Array.from({ length: 10 }, (_, column) => ({
    name: column ? `detail_${column}` : "id",
    data_type: "VARCHAR",
  }));
  return {
    columns,
    start_row,
    end_of_result: end_row >= 240,
    rows: Array.from({ length: Math.min(240, end_row) - start_row }, (_, row) =>
      columns.map((column) => `${start_row + row} ${column.name}`),
    ),
  };
}

async function _expectReadingPosition(mode: "table" | "json", position: DatabaseReadingPosition): Promise<void> {
  if (mode === "json") {
    const target = position.jsonPosition!;
    await expect
      .poll(() => {
        const scroller = document.querySelector<HTMLElement>(".viewer__json-scroll");
        const current = scroller ? readJsonPosition(scroller) : null;
        return current?.row === target.row ? Math.abs(current.offset - target.offset) : Infinity;
      })
      .toBeLessThan(0.02);
    return;
  }
  await expect
    .poll(() => {
      const grid = document.querySelector<HTMLElement>(".ag-root");
      const api = grid && getGridApi(grid);
      const rendered = api?.getDisplayedRowAtIndex(api.getFirstDisplayedRowIndex());
      return rendered?.rowHeight ? Math.floor(api!.getVerticalPixelRange().top / rendered.rowHeight) : undefined;
    })
    .toBe(position.tablePosition?.row);
  if (position.tablePosition?.column)
    await expect
      .element(page.getByRole("columnheader", { name: position.tablePosition.column, exact: true }))
      .toBeVisible();
}

async function _closeControls(): Promise<void> {
  await commands.mobileTap(page.getByRole("button", { name: "Close Controls", exact: true }).selector);
}

async function _editDraft(editor: ReturnType<typeof page.getByRole>, sql: string): Promise<void> {
  await commands.mobileTap(editor.selector);
  await userEvent.keyboard(`{Control>}a{/Control}${sql}`);
}

function _deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((complete) => {
    resolve = complete;
  });
  return { promise, resolve };
}
