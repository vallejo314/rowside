/**
 * Exercise the picker, grid, and API adapter in Chromium. MSW supplies workbook
 * responses. The test covers UI confirmation and focus, not workbook parsing.
 */
import { MantineProvider } from "@mantine/core";
import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { createWorkbookApi } from "../api/workbookApi";
import type { WorkbookCatalog, WorkbookInspection, WorkbookPreview, WorkbookSelection } from "./contracts";
import { WorkbookPicker } from "./WorkbookPicker";
import { workbookDatasetFactory } from "./testFactories";
import "@mantine/core/styles.css";
import "../styles.css";

const catalog: WorkbookCatalog = {
  notice: "Uses saved formula results.",
  sheets: [
    {
      sheet_id: "orders",
      name: "Orders",
      hidden: false,
      tables: [
        {
          name: "OrdersData",
          rectangle: { top: 4, left: 2, bottom: 6, right: 4 },
          columns: ["id", "client", "amount"],
          header_rows: 1,
          totals_rows: 0,
        },
      ],
    },
  ],
};
const dataset = workbookDatasetFactory.build({
  columns: [
    { name: "id", data_type: "INTEGER" },
    { name: "client", data_type: "VARCHAR" },
    { name: "amount", data_type: "DOUBLE" },
  ],
  warnings: [catalog.notice],
});
const inspection: WorkbookInspection = {
  sheet_name: dataset.sheet_name,
  rectangle: dataset.rectangle,
  columns: dataset.columns,
  row_count: dataset.row_count,
  warnings: dataset.warnings,
};
const preview: WorkbookPreview = {
  rectangle: dataset.rectangle,
  rows: [
    ["id", "client", "amount"],
    [1, "Café Client", 12.3],
    [2, "Second Client", 24.6],
  ].map((values) =>
    values.map((value) => ({ value, formula: false, missing_cache: false, error: false, truncated: false })),
  ),
  merges: [],
};
const worker = setupWorker();
const api = createWorkbookApi("/api/browser-test");

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
afterEach(() => worker.resetHandlers());
afterAll(() => worker.stop());

it.each([
  { label: "wide Table", width: 1280, customRange: false },
  { label: "narrow Table", width: 600, customRange: false },
  { label: "wide range", width: 1280, customRange: true },
  { label: "narrow range", width: 600, customRange: true },
])("requires inspection before importing a $label", async ({ width, customRange }) => {
  await page.viewport(width, 900);
  const onSelect = vi.fn();
  const inspected: WorkbookSelection[] = [];
  const selected: WorkbookSelection[] = [];
  worker.use(
    http.get("/api/browser-test/workbook", () => HttpResponse.json(catalog)),
    http.post("/api/browser-test/workbook/preview", () => HttpResponse.json(preview)),
    http.post("/api/browser-test/workbook/inspect", async ({ request }) => {
      const selection = (await request.json()) as WorkbookSelection;
      inspected.push(selection);
      return HttpResponse.json(
        selection.rectangle ? { ...inspection, rectangle: selection.rectangle, row_count: 1 } : inspection,
      );
    }),
    http.post("/api/browser-test/workbook/select", async ({ request }) => {
      const selection = (await request.json()) as WorkbookSelection;
      selected.push(selection);
      return HttpResponse.json(
        selection.rectangle ? { ...dataset, rectangle: selection.rectangle, row_count: 1 } : dataset,
      );
    }),
  );
  await render(
    <MantineProvider>
      <main className="viewer viewer--dark">
        <WorkbookPicker api={api} onSelect={onSelect} />
      </main>
    </MantineProvider>,
  );

  await expect.element(page.getByRole("heading", { name: "Choose a Table or Cell Range" })).toHaveFocus();
  await expect.element(page.getByRole("gridcell", { name: "Café Client", exact: true })).toBeVisible();
  const firstHeader = page.getByRole("columnheader", { name: "B", exact: true }).element();
  const secondHeader = page.getByRole("columnheader", { name: "C", exact: true }).element();
  const resizeHandle = firstHeader.querySelector<HTMLElement>(".ag-header-cell-resize");
  if (!resizeHandle) throw new Error("Missing workbook column resize handle");
  const initialWidth = firstHeader.getBoundingClientRect().width;
  await userEvent.dragAndDrop(resizeHandle, secondHeader);
  await expect
    .poll(() => page.getByRole("columnheader", { name: "B", exact: true }).element().getBoundingClientRect().width)
    .toBeGreaterThan(initialWidth + 20);
  await expect.element(page.getByRole("combobox", { name: "Table or Range" })).toBeVisible();
  await expect.element(page.getByRole("textbox", { name: "Cell Range" })).toBeVisible();
  await expect.element(page.getByRole("textbox", { name: "Jump to Cell" })).toBeVisible();
  await expect.element(page.getByText("Showing B4:D6")).toBeVisible();
  const picker = document.querySelector<HTMLElement>(".workbook-picker")!;
  expect(picker.scrollWidth).toBeLessThanOrEqual(picker.clientWidth + 1);
  page.getByRole("heading", { name: "Choose a Table or Cell Range" }).element().focus();
  await userEvent.tab();
  await expect.element(page.getByRole("combobox", { name: /^Worksheet/ })).toHaveFocus();
  const confirm = page.getByRole("button", { name: "Use Selection", exact: true });
  await expect.element(confirm).toBeDisabled();
  expect(selected).toEqual([]);

  await page.getByRole("button", { name: "Preview Selection", exact: true }).click();
  await expect.element(page.getByRole("region", { name: "Selection column names and types" })).toBeVisible();
  await expect.element(page.getByRole("gridcell", { name: "Café Client", exact: true })).toBeVisible();
  await expect
    .poll(() => page.getByRole("columnheader", { name: "B", exact: true }).element().getBoundingClientRect().width)
    .toBeGreaterThan(initialWidth + 20);
  const tableSelection = { sheet_id: "orders", table_name: "OrdersData", has_headers: true };
  expect(inspected).toEqual([tableSelection]);
  expect(selected).toEqual([]);
  await expect.element(confirm).toBeEnabled();
  const selection: WorkbookSelection = customRange
    ? { sheet_id: "orders", rectangle: { top: 4, left: 2, bottom: 5, right: 4 }, has_headers: true }
    : tableSelection;
  if (customRange) {
    await userEvent.selectOptions(page.getByRole("combobox", { name: "Table or Range" }), "");
    await page.getByRole("textbox", { name: "Cell Range" }).fill("B4:D5");
    await expect.element(confirm).toBeDisabled();
    expect(inspected).toEqual([tableSelection]);
    await page.getByRole("button", { name: "Preview Selection", exact: true }).click();
    await expect.element(page.getByRole("region", { name: "Selection column names and types" })).toBeVisible();
    expect(inspected).toEqual([tableSelection, selection]);
    await expect.element(confirm).toBeEnabled();
  }
  await confirm.click();
  const imported = customRange ? { ...dataset, rectangle: selection.rectangle, row_count: 1 } : dataset;
  await expect.poll(() => onSelect.mock.calls).toEqual([[imported, selection]]);
  expect(selected).toEqual([selection]);
});
