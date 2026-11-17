import { StrictMode } from "react";
import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, beforeEach, expect, inject, it, onTestFinished } from "vitest";
import { commands, page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import type { QueryRunBody, QueryRowsRequest } from "../api/types";
import { queryRunResponseFactory } from "../api/testFactories";
import { EXPIRED_RESULT_MESSAGE } from "../api/responses";
import type { DatabaseCatalog, DatabaseSavedView } from "../database/types";
import { savedViewFactory } from "../viewer/testFactories";
import { mobileViewport } from "../../test-support/mobile/viewport";
import { DatabaseReader } from "./DatabaseReader";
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
  await commands.mobileTap(page.getByRole("button", { name: "Browse Database", exact: true }).selector);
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

it.each([200, 410])("checks a cached resource with %s and retains each database's draft and result", async (status) => {
  const fixture = await _openDatabase();
  await expect.element(page.getByRole("gridcell", { name: "1", exact: true })).toBeVisible();
  const editor = page.getByRole("textbox", { name: "SQL query", exact: true });
  await _editDraft(editor, "SELECT 7 AS id FROM demo.orders");
  await _controls();
  await page.getByRole("textbox", { name: "View Name", exact: true }).fill("Primary name draft");
  const source = page.getByRole("combobox", { name: "Database Source", exact: true });
  await userEvent.selectOptions(source, OTHER);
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
    await userEvent.selectOptions(source, PRIMARY);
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
    await userEvent.selectOptions(source, OTHER);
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

async function _openDatabase({ retry = false } = {}) {
  const base = savedViewFactory.build({ kind: "shared", name: "Saved Database Orders" });
  const view: DatabaseSavedView = {
    ...base,
    definition: {
      ...base.definition,
      version: 3,
      source: { kind: "database", resource_id: PRIMARY, engine: "postgres" },
      sql: "SELECT 1 AS id FROM demo.orders",
    },
  };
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
      HttpResponse.json({ views: params.resource === PRIMARY ? [view] : [], initial_view: null }),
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
