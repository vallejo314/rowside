import { getGridApi, type GridApi } from "ag-grid-community";
import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, beforeEach, expect, inject, it } from "vitest";
import { commands, page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { App } from "../App";
import { createHostedApi } from "../api/hostedApi";
import type { QueryRowsRequest } from "../api/types";
import { baselineRoutes } from "../../test-support/mobile/baselineFixtures";
import { mswFixtureHandlers } from "../../test-support/mobile/mswFixtures";
import { mobileViewport } from "../../test-support/mobile/viewport";
import { FIRST_ID, TABLE_COLUMNS, TABLE_RESULT_ID, readingRows } from "../../test-support/mobile/readingFixtures";
import "@mantine/core/styles.css";
import "../styles.css";

const worker = setupWorker();

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
beforeEach(async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
});
afterEach(() => worker.resetHandlers());
afterAll(() => worker.stop());

it("pans to distant columns and loads more rows without selecting cells or rerunning SQL", async () => {
  const { reads, runs } = await _openTable();
  const grid = page.getByRole("grid", { name: "" });
  const api = getGridApi(grid.element())!;
  expect(api).toBeDefined();
  const viewport = document.querySelector<HTMLElement>(".ag-grid-viewport")!;
  const target = page.elementLocator(viewport);
  let trustedTouches = 0;
  viewport.addEventListener(
    "touchstart",
    (event) => {
      if (event.isTrusted) trustedTouches++;
    },
    { passive: true },
  );
  expect(api.getCellRanges()).toHaveLength(0);
  for (let swipe = 0; swipe < 4 && viewport.scrollLeft < viewport.scrollWidth - viewport.clientWidth; swipe++) {
    const movement = await commands.mobilePan(target.selector, { x: 700, y: 0 });
    expect(movement.after.left).toBeGreaterThan(movement.before.left);
  }
  const lastHeader = page.getByRole("columnheader", { name: "column_12", exact: true });
  await expect.element(lastHeader).toBeVisible();
  const header = lastHeader.element().getBoundingClientRect();
  expect(header.right).toBeLessThanOrEqual(viewport.getBoundingClientRect().right);
  expect(api.getCellRanges()).toHaveLength(0);
  for (let swipe = 0; swipe < 8 && api.getFirstDisplayedRowIndex() < 55; swipe++) {
    const movement = await commands.mobilePan(target.selector, { x: 0, y: 500 });
    expect(movement.after.top).toBeGreaterThan(movement.before.top);
    await expect.poll(() => api.getDisplayedRowAtIndex(api.getFirstDisplayedRowIndex())?.data).toBeDefined();
  }
  expect(api.getFirstDisplayedRowIndex()).toBeGreaterThanOrEqual(50);
  expect(reads.some((request) => request.start_row >= 50)).toBe(true);
  expect(trustedTouches).toBeGreaterThan(0);
  expect(api.getCellRanges()).toHaveLength(0);
  expect(runs.count).toBe(1);
  expect(page.getByRole("alert").query()).toBeNull();
  const visible = api.getFirstDisplayedRowIndex();
  const cell = page.getByRole("gridcell", { name: `Delivery instructions for row ${visible + 1}`, exact: true });
  await commands.mobileTap(cell.selector);
  await expect.poll(() => api.getCellRanges()?.length).toBe(1);
  const selected = _ranges(api);
  const movement = await commands.mobilePan(target.selector, { x: 0, y: 300 });
  expect(movement.after.top).toBeGreaterThan(movement.before.top);
  expect(_ranges(api)).toEqual(selected);
});

it("opens the string filter with touch and retains its result state in short landscape", async () => {
  const { reads, runs } = await _openTable();
  await mobileViewport(900, 375);
  const filter = document.querySelector<HTMLElement>('.ag-header-cell[col-id="status"] .ag-header-cell-filter-button')!;
  await commands.mobileTap(page.elementLocator(filter).selector);
  const condition = page.getByRole("combobox", { name: "status text condition", exact: true });
  await expect.element(condition).toBeVisible();
  expect(condition.element().getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
  await commands.mobileTap(condition.selector);
  const equals = page.getByRole("option", { name: "Equals", exact: true });
  await expect.element(equals).toBeVisible();
  const equalsBounds = equals.element().getBoundingClientRect();
  expect(equalsBounds.height).toBeGreaterThanOrEqual(44);
  expect(equalsBounds.top).toBeGreaterThanOrEqual(0);
  expect(equalsBounds.bottom).toBeLessThanOrEqual(innerHeight);
  await commands.mobileTap(equals.selector);
  await expect.element(condition).toHaveValue("Equals");
  await commands.mobileTap(page.getByRole("button", { name: "Choose Values", exact: true }).selector);
  await expect.element(page.getByRole("button", { name: 'Show only "Review" in status', exact: true })).toBeVisible();
  const popup = document.querySelector<HTMLElement>(".string-filter")!;
  // Keep the expanded filter popup inside the viewport after its choices resize.
  await expect.poll(() => popup.getBoundingClientRect().left).toBeGreaterThanOrEqual(0);
  await expect.poll(() => popup.getBoundingClientRect().right).toBeLessThanOrEqual(innerWidth);
  await expect.poll(() => popup.getBoundingClientRect().top).toBeGreaterThanOrEqual(0);
  await expect.poll(() => popup.getBoundingClientRect().bottom).toBeLessThanOrEqual(innerHeight);
  await commands.mobileTap(page.getByRole("button", { name: 'Show only "Review" in status', exact: true }).selector);
  await userEvent.keyboard("{Escape}");
  await expect.element(page.getByRole("gridcell", { name: (FIRST_ID + 200n).toString(), exact: true })).toBeVisible();
  const api = getGridApi(page.getByRole("grid", { name: "" }).element())!;
  expect(api.getFilterModel()).toEqual({ status: { kind: "values", values: ["Review"] } });
  expect(reads.at(-1)?.filters).toEqual({ status: { kind: "values", values: ["Review"] } });
  expect(runs.count).toBe(1);
  expect(page.getByRole("alert").query()).toBeNull();
});

async function _openTable() {
  const reads: QueryRowsRequest[] = [];
  const runs = { count: 0 };
  const routes = baselineRoutes("file", "light", { fileShared: false }).filter((route) =>
    ["/api/viewer/source", "/api/viewer/state"].includes(route.path),
  );
  worker.use(
    http.get("/api/viewer/schema", () => HttpResponse.json({ columns: TABLE_COLUMNS })),
    http.post("/api/viewer/query/run", () => {
      runs.count++;
      return HttpResponse.json({ result_id: TABLE_RESULT_ID, block: readingRows(0, 50) });
    }),
    http.post("/api/viewer/query/rows", async ({ request }) => {
      const body = (await request.json()) as QueryRowsRequest;
      expect(body.result_id).toBe(TABLE_RESULT_ID);
      expect(body.end_row - body.start_row).toBe(50);
      expect(body.sorts).toEqual([]);
      const review =
        JSON.stringify(body.filters) === JSON.stringify({ status: { kind: "values", values: ["Review"] } });
      if (!review) expect(body.filters).toEqual({});
      reads.push(body);
      return HttpResponse.json(readingRows(body.start_row, body.end_row, review));
    }),
    http.post("/api/viewer/query/values", async ({ request }) => {
      expect(await request.json()).toEqual({ result_id: TABLE_RESULT_ID, column: "status" });
      return HttpResponse.json({ kind: "values", values: ["Ready", "Review"] });
    }),
    ...mswFixtureHandlers(routes),
  );
  await render(<App api={createHostedApi("synthetic-touch-table")} />);
  await expect.element(page.getByRole("gridcell", { name: FIRST_ID.toString(), exact: true })).toBeVisible();
  return { reads, runs };
}

function _ranges(api: GridApi) {
  return (api.getCellRanges() ?? []).map((range) => ({
    start: range.startRow?.rowIndex,
    end: range.endRow?.rowIndex,
    columns: range.columns.map((column) => column.getColId()),
  }));
}
