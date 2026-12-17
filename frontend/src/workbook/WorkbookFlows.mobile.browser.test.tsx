import { StrictMode } from "react";
import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, beforeEach, expect, inject, it, onTestFinished } from "vitest";
import { commands, page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { App } from "../App";
import { createHostedApi } from "../api/hostedApi";
import { queryRunResponseFactory } from "../api/testFactories";
import type { QueryRunBody } from "../api/types";
import { savedViewFactory } from "../viewer/testFactories";
import type { SavedViewDefinition } from "../viewer/types";
import { mobileViewport } from "../../test-support/mobile/viewport";
import { workbookDatasetFactory } from "./testFactories";
import type { WorkbookCatalog, WorkbookSelection } from "./types";
import "@mantine/core/styles.css";
import "../styles.css";

type FixtureOptions = { restored?: WorkbookSelection; applyWait?: Promise<void>; inspectWait?: Promise<void> };

const worker = setupWorker();
const TABLE: WorkbookSelection = { sheet_id: "1", table_name: "OrdersTable", has_headers: true };
const RANGE: WorkbookSelection = {
  sheet_id: "1",
  rectangle: { top: 1, left: 1, bottom: 2, right: 1 },
  has_headers: true,
};

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
beforeEach(async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
});
afterEach(() => worker.resetHandlers());
afterAll(() => worker.stop());

it.each([
  { name: "Table", selection: TABLE },
  { name: "A1 range", selection: RANGE },
])("restores a saved workbook $name across rotation without mounting the chooser", async ({ selection }) => {
  const pending = _deferred();
  let chooserMounted = false;
  const observer = new MutationObserver((records) => {
    chooserMounted ||= records.some((record) =>
      [...record.addedNodes].some(
        (node) =>
          node instanceof Element &&
          (node.matches(".workbook-picker") || Boolean(node.querySelector(".workbook-picker"))),
      ),
    );
  });
  observer.observe(document.body, { childList: true, subtree: true });
  onTestFinished(() => observer.disconnect());
  const fixture = await _openWorkbook({ restored: selection, applyWait: pending.promise });
  try {
    await expect.poll(() => fixture.applies.length).toBe(1);
    await expect.element(page.getByText("Opening saved view…", { exact: true })).toBeVisible();
    expect(page.getByRole("heading", { name: "Choose a Table or Cell Range", exact: true }).query()).toBeNull();
    await mobileViewport(900, 375);
    pending.resolve();
    await expect.element(page.getByRole("gridcell", { name: "11", exact: true })).toBeVisible();
    await mobileViewport(320, 568);
    const main = page.getByRole("main").element();
    expect(main.scrollWidth).toBeLessThanOrEqual(main.clientWidth);
    await expect
      .element(page.getByRole("heading", { name: "Query · Saved Workbook · Shared", exact: true }))
      .toBeVisible();
    expect(fixture.applies).toEqual([fixture.view.definition]);
    expect(fixture.selected).toEqual([]);
    expect(fixture.runs).toEqual([]);
    expect(fixture.requests.some((request) => request === "GET /api/viewer/workbook")).toBe(false);
    expect(chooserMounted).toBe(false);
    expect(page.getByRole("alert").query()).toBeNull();
  } finally {
    pending.resolve();
  }
});

it.each([
  { name: "Table", selection: TABLE },
  { name: "typed A1 range", selection: RANGE },
])("inspects and imports a $name, then cancels a reopened chooser without rerunning", async ({ selection }) => {
  const pending = _deferred();
  const fixture = await _openWorkbook({ inspectWait: pending.promise });
  try {
    await expect.element(page.getByRole("gridcell", { name: "11", exact: true })).toBeVisible();
    const choice = page.getByRole("combobox", { name: "Table or Range", exact: true });
    const range = page.getByRole("textbox", { name: "Cell Range", exact: true });
    await commands.mobileTap(choice.selector);
    const option = page.getByRole("option", { name: selection.table_name ? /^OrdersTable/ : "Custom Range" });
    await expect.element(option).toBeVisible();
    expect(option.element().getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
    await commands.mobileTap(option.selector);
    if (!selection.table_name) {
      await commands.mobileTap(range.selector);
      await userEvent.keyboard("{Control>}a{/Control}A1:A2");
    }
    const confirm = page.getByRole("button", { name: "Use Selection", exact: true });
    await expect.element(confirm).toBeDisabled();
    await commands.mobileTap(page.getByRole("button", { name: "Preview Selection", exact: true }).selector);
    await expect.poll(() => fixture.inspected.length).toBe(1);
    expect(fixture.selected).toEqual([]);
    await mobileViewport(900, 375);
    pending.resolve();
    await expect.element(confirm).toBeEnabled();
    await expect.element(range).toHaveValue(selection.table_name ? "A1:A3" : "A1:A2");
    expect(fixture.inspected).toEqual([selection]);
    await commands.mobileTap(confirm.selector);
    const controls = page.getByRole("button", { name: "Controls", exact: true });
    await expect.element(controls).toHaveFocus();
    await expect.element(page.getByRole("textbox", { name: "SQL query", exact: true })).toBeVisible();
    expect(fixture.selected).toEqual([selection]);
    await expect.poll(() => fixture.runs.length).toBe(1);
    expect(fixture.runs[0]).toMatchObject({ dataset_id: fixture.dataset.dataset_id, sql: "SELECT * FROM data" });
    await expect.element(page.getByRole("gridcell", { name: "11", exact: true })).toBeVisible();
    const grid = page.getByRole("grid", { name: "" }).element();
    const change = page.getByRole("button", { name: "Change Dataset", exact: true });
    await commands.mobileTap(change.selector);
    await expect
      .element(page.getByRole("heading", { name: "Choose a Table or Cell Range", exact: true }))
      .toHaveFocus();
    await commands.mobileTap(page.getByRole("button", { name: "Cancel", exact: true }).selector);
    await expect.element(change).toHaveFocus();
    expect(page.getByRole("grid", { name: "" }).element()).toBe(grid);
    expect(fixture.runs).toHaveLength(1);
    expect(fixture.selected).toHaveLength(1);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(innerWidth);
    expect(page.getByRole("alert").query()).toBeNull();
  } finally {
    pending.resolve();
  }
});

async function _openWorkbook({ restored, applyWait, inspectWait }: FixtureOptions) {
  const result = queryRunResponseFactory.build({ result_id: "c".repeat(32), block: { rows: [[11], [22]] } });
  const dataset = workbookDatasetFactory.build({
    sheet_name: "W".repeat(31),
    rectangle: { top: 1, left: 1, bottom: 3, right: 1 },
    columns: result.block.columns,
  });
  const catalog: WorkbookCatalog = {
    notice: "Uses saved formula results.",
    sheets: [
      {
        sheet_id: "1",
        name: dataset.sheet_name,
        hidden: false,
        tables: [
          { name: "OrdersTable", rectangle: dataset.rectangle, columns: ["id"], header_rows: 1, totals_rows: 0 },
        ],
      },
    ],
  };
  const view = savedViewFactory.build({
    kind: "shared",
    name: "Saved Workbook",
    definition: { source: { workbook: restored ?? TABLE } },
  });
  const requests: string[] = [];
  const applies: SavedViewDefinition[] = [];
  const inspected: WorkbookSelection[] = [];
  const selected: WorkbookSelection[] = [];
  const runs: QueryRunBody[] = [];
  let currentSelection = restored ?? TABLE;
  const currentDataset = () =>
    currentSelection.rectangle ? { ...dataset, rectangle: currentSelection.rectangle, row_count: 1 } : dataset;
  const currentBlock = () => ({ ...result.block, rows: currentSelection.rectangle ? [[11]] : result.block.rows });
  const observe = ({ request }: { request: Request }) => {
    const path = new URL(request.url).pathname;
    if (path.startsWith("/api/viewer/")) {
      expect(request.headers.get("Authorization")).toBe("Bearer synthetic-mobile-workbook");
      requests.push(`${request.method} ${path}`);
    }
  };
  worker.events.on("request:start", observe);
  onTestFinished(() => worker.events.removeListener("request:start", observe));
  worker.use(
    http.get("/api/viewer/source", () =>
      HttpResponse.json({ filename: "orders.xlsx", size_bytes: 100, reader: { format: "xlsx" } }),
    ),
    http.get("/api/viewer/state", () =>
      HttpResponse.json({
        scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
        preferences: { theme: "light", revision: 0 },
        views: restored ? [view] : [],
        initial_view: restored ? { source: view.definition.source, view } : null,
      }),
    ),
    http.get("/api/viewer/workbook", () => HttpResponse.json(catalog)),
    http.post("/api/viewer/workbook/preview", () =>
      HttpResponse.json({
        rectangle: dataset.rectangle,
        merges: [],
        rows: [["id"], [11], [22]].map((row) =>
          row.map((value) => ({ value, formula: false, missing_cache: false, error: false, truncated: false })),
        ),
      }),
    ),
    http.post("/api/viewer/workbook/inspect", async ({ request }) => {
      currentSelection = (await request.json()) as WorkbookSelection;
      inspected.push(currentSelection);
      await inspectWait;
      const { sheet_name, rectangle, columns, row_count, warnings } = currentDataset();
      return HttpResponse.json({ sheet_name, rectangle, columns, row_count, warnings });
    }),
    http.post("/api/viewer/workbook/select", async ({ request }) => {
      currentSelection = (await request.json()) as WorkbookSelection;
      selected.push(currentSelection);
      return HttpResponse.json(currentDataset());
    }),
    http.get("/api/viewer/schema", ({ request }) => {
      expect(new URL(request.url).searchParams.get("dataset_id")).toBe(dataset.dataset_id);
      return HttpResponse.json({ columns: result.block.columns });
    }),
    http.post("/api/viewer/query/run", async ({ request }) => {
      runs.push((await request.json()) as QueryRunBody);
      return HttpResponse.json({ ...result, block: currentBlock() });
    }),
    http.post("/api/viewer/query/apply", async ({ request }) => {
      applies.push((await request.json()) as SavedViewDefinition);
      await applyWait;
      return HttpResponse.json({ ...result, block: currentBlock(), dataset: currentDataset() });
    }),
  );
  await render(
    <StrictMode>
      <App api={createHostedApi("synthetic-mobile-workbook")} />
    </StrictMode>,
  );
  return { result, dataset, view, requests, applies, inspected, selected, runs };
}

function _deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((complete) => {
    resolve = complete;
  });
  return { promise, resolve };
}
