import { chooseControl } from "../../test-support/chooseControl";
import type { StoredViewerState } from "../viewer/types";
import { StrictMode } from "react";
import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, beforeEach, expect, inject, it, onTestFinished } from "vitest";
import { commands, page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { baselineRoutes } from "../../test-support/mobile/baselineFixtures";
import { mswFixtureHandlers } from "../../test-support/mobile/mswFixtures";
import { mobileViewport } from "../../test-support/mobile/viewport";
import { EmbeddedApp } from "./EmbeddedApp";
import { COMPACT_QUERY } from "../viewer/compactReader";
import "@mantine/core/styles.css";
import "../styles.css";

const worker = setupWorker();
const TOKEN = "synthetic-mobile-session";

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
beforeEach(async () => {
  const profile = inject("mobileProfile");
  await mobileViewport(profile.viewport.width, profile.viewport.height);
  expect({ width: innerWidth, height: innerHeight }).toEqual(profile.viewport);
  expect(devicePixelRatio).toBe(profile.deviceScaleFactor);
  expect(navigator.maxTouchPoints).toBeGreaterThan(0);
  if (profile.device) expect(navigator.userAgent).toContain("Android");
  expect(matchMedia("(pointer: coarse)").matches).toBe(true);
  expect(matchMedia(COMPACT_QUERY).matches).toBe(true);
});
afterEach(() => worker.resetHandlers());
afterAll(() => worker.stop());

it.each([
  { label: "a file", shared: false },
  { label: "a shared file", shared: true },
])("preserves $label across Controls and viewport changes", async ({ shared }) => {
  const state = baselineRoutes("file", "dark", { fileShared: shared }).find(
    (route) => route.path === "/api/viewer/state",
  )!.body as StoredViewerState;
  const selectedName = state.views[0]?.name ?? "New View";
  const requests = await _openReader("file", shared);
  const editor = page.getByRole("textbox", { name: "SQL query", exact: true });
  await expect.element(page.getByRole("button", { name: "Run", exact: true })).toBeEnabled();
  const grid = page.getByRole("grid", { name: "" }).element();
  const draft = "SELECT status FROM data LIMIT 7";
  await _editDraft(editor, draft);
  const id = page.getByRole("columnheader", { name: /^id\b/ });
  await commands.mobileTap(id.selector);
  await expect.element(id).toHaveAttribute("aria-sort", "ascending");
  await expect.poll(() => requests.filter((request) => request.endsWith("/query/rows")).length).toBe(1);

  await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
  await expect.element(page.getByRole("combobox", { name: "Saved Views", exact: true })).toHaveValue(selectedName);
  await chooseControl(page.getByRole("combobox", { name: "Export Query Result", exact: true }), "csv");
  const link = page.getByRole("textbox", { name: "CSV download link", exact: true });
  await expect.element(link).toBeVisible();
  const url = (link.element() as HTMLInputElement).value;
  await userEvent.keyboard("{Escape}");

  const stableRequests = [...requests];
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.height, viewport.width);
  await expect.element(editor).toHaveTextContent(draft);
  await expect.element(id).toHaveAttribute("aria-sort", "ascending");
  expect(page.getByRole("grid", { name: "" }).element()).toBe(grid);
  await expect.element(link).toHaveValue(url);
  await mobileViewport(viewport.width, viewport.height);
  await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
  await expect.element(page.getByRole("combobox", { name: "Saved Views", exact: true })).toHaveValue(selectedName);
  await expect.element(link).toHaveValue(url);
  expect(requests).toEqual(stableRequests);

  await chooseControl(page.getByRole("combobox", { name: "View", exact: true }), "json");
  await userEvent.keyboard("{Escape}");
  await expect.poll(() => document.querySelector(".viewer__json-scroll")?.textContent).toContain("9007199254740993");
  expect(document.querySelector(".viewer__json-scroll")?.textContent).toContain('"customer_delivery_instructions"');
  await expect.element(editor).toHaveTextContent(draft);
  _expectRequests(requests, "/api/viewer/query/run", shared ? 0 : 1);
  _expectRequests(requests, "/api/viewer/query/apply", shared ? 1 : 0);
  _expectRequests(requests, "/api/viewer/query/export/csv", 1);
  _expectRequests(requests, "/api/viewer/query/json", 1);
  _expectSessionRequests(requests);
  expect(page.getByRole("alert").query()).toBeNull();
});

it("preserves a restored database result and explorer search across viewport changes", async () => {
  const requests = await _openReader("database");
  const editor = page.getByRole("textbox", { name: "SQL query", exact: true });
  await expect.element(page.getByRole("button", { name: "Run", exact: true })).toBeEnabled();
  await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
  await expect
    .element(page.getByRole("combobox", { name: "Database Source", exact: true }))
    .toHaveValue("Quarterly Customer Orders — International Distribution and Reconciliation");
  await expect
    .element(page.getByRole("combobox", { name: "Saved Views", exact: true }))
    .toHaveValue("Quarterly Customer Orders — International Distribution and Reconciliation");
  await commands.mobileTap(page.getByRole("button", { name: "Close Controls", exact: true }).selector);
  const grid = page.getByRole("grid", { name: "" }).element();
  const draft = "SELECT status FROM demo.orders LIMIT 7";
  await _editDraft(editor, draft);
  await commands.mobileTap(page.getByRole("button", { name: "Browse DB", exact: true }).selector);
  const search = page.getByRole("textbox", { name: "Search Database", exact: true });
  await search.fill("orders");
  await userEvent.keyboard("{Escape}");
  const stableRequests = [...requests];
  await mobileViewport(900, 375);
  await expect.element(editor).toHaveTextContent(draft);
  expect(page.getByRole("grid", { name: "" }).element()).toBe(grid);
  await commands.mobileTap(page.getByRole("button", { name: "Browse DB", exact: true }).selector);
  await expect.element(search).toHaveValue("orders");
  await userEvent.keyboard("{Escape}");
  expect(requests).toEqual(stableRequests);
  await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
  await chooseControl(page.getByRole("combobox", { name: "Result View", exact: true }), "json");
  await commands.mobileTap(page.getByRole("button", { name: "Close Controls", exact: true }).selector);
  await expect.poll(() => document.querySelector(".viewer__json-scroll")?.textContent).toContain("9007199254740993");
  await expect.element(editor).toHaveTextContent(draft);
  _expectRequests(requests, "/api/viewer/database/query/run", 1);
  _expectRequests(requests, "/api/viewer/database/query/json", 1);
  _expectSessionRequests(requests);
  expect(page.getByRole("alert").query()).toBeNull();
});

it.each(["file", "database"] as const)(
  "keeps %s rows and Controls usable in narrow and short viewports",
  async (kind) => {
    const requests = await _openReader(kind);
    await expect.element(page.getByRole("button", { name: "Run", exact: true })).toBeEnabled();
    if (kind === "file") {
      const id = page.getByRole("columnheader", { name: /^id\b/ });
      await commands.mobileTap(id.selector);
      await expect.element(id).toHaveAttribute("aria-sort", "ascending");
      await expect.poll(() => requests.filter((request) => request.endsWith("/query/rows")).length).toBe(1);
    }
    const grid = page.getByRole("grid", { name: "" }).element();
    let exportUrl: string | undefined;
    for (const size of [
      { width: 320, height: 568 },
      { width: 900, height: 375 },
      { width: 427, height: 480 },
    ]) {
      await mobileViewport(size.width, size.height);
      const main = document.querySelector<HTMLElement>("main.viewer")!;
      const controls = page.getByRole("button", { name: "Controls", exact: true });
      await expect.element(controls).toBeVisible();
      if (kind === "file") {
        expect(controls.element().closest(".viewer__query-actions")).not.toBeNull();
        expect(main.querySelector(".viewer__heading")).toBeNull();
      }
      expect(main.scrollWidth).toBeLessThanOrEqual(main.clientWidth);
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(innerWidth);
      const cell = page.getByRole("gridcell", { name: "Awaiting International Reconciliation", exact: true });
      await expect.element(cell).toBeVisible();
      const row = cell.element().closest<HTMLElement>('[role="row"]')!;
      const viewport = cell.element().closest<HTMLElement>(".ag-grid-viewport")!;
      expect(row.getBoundingClientRect().height).toBeGreaterThan(0);
      expect(row.getBoundingClientRect().bottom).toBeLessThanOrEqual(viewport.getBoundingClientRect().bottom);
      main.querySelector<HTMLElement>(".viewer__result-pane")!.scrollIntoView({ block: "start" });
      if (kind === "file") {
        const pane = main.querySelector<HTMLElement>(".viewer__result-pane")!.getBoundingClientRect();
        const inset = parseFloat(getComputedStyle(main).paddingTop);
        expect(Math.abs(pane.top - main.getBoundingClientRect().top - inset)).toBeLessThanOrEqual(1);
        expect(Math.abs(pane.height - main.clientHeight + inset * 2)).toBeLessThanOrEqual(1);
        expect(main.querySelector(".viewer__query")!.getBoundingClientRect().bottom).toBeLessThanOrEqual(pane.top);
      }
      const rowRect = row.getBoundingClientRect();
      expect(rowRect.top).toBeGreaterThanOrEqual(main.getBoundingClientRect().top);
      expect(rowRect.bottom).toBeLessThanOrEqual(main.getBoundingClientRect().bottom);
      expect(page.getByRole("grid", { name: "" }).element()).toBe(grid);
      await commands.mobileTap(controls.selector);
      const dialog = page.getByRole("dialog", { name: "Controls", exact: true });
      await expect.element(dialog).toBeVisible();
      if (kind === "file") {
        await expect.element(dialog.getByRole("heading", { level: 1 })).toBeVisible();
        expect(dialog.element().querySelector(".viewer__eyebrow")?.textContent).toBe("SLACK PARQUET");
      }
      expect(dialog.element().scrollWidth).toBeLessThanOrEqual(dialog.element().clientWidth);
      if (!exportUrl) {
        await chooseControl(page.getByRole("combobox", { name: "Export Query Result", exact: true }), "csv");
        const link = page.getByRole("textbox", { name: "CSV download link", exact: true });
        await expect.element(link).toBeVisible();
        exportUrl = (link.element() as HTMLInputElement).value;
      }
      await expect
        .element(page.getByRole("textbox", { name: "CSV download link", exact: true }))
        .toHaveValue(exportUrl);
      const close = page.getByRole("button", { name: "Close Controls", exact: true });
      const closeRect = close.element().getBoundingClientRect();
      expect(closeRect.top).toBeGreaterThanOrEqual(0);
      expect(closeRect.bottom).toBeLessThanOrEqual(innerHeight);
      await commands.mobileTap(close.selector);
      await expect.element(cell).toBeVisible();
      const currentRow = cell.element().closest<HTMLElement>('[role="row"]')!.getBoundingClientRect();
      expect(currentRow.height).toBeGreaterThan(0);
      expect(currentRow.bottom).toBeLessThanOrEqual(viewport.getBoundingClientRect().bottom);
    }
    await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
    await chooseControl(
      page.getByRole("combobox", { name: kind === "file" ? "View" : "Result View", exact: true }),
      "json",
    );
    await commands.mobileTap(page.getByRole("button", { name: "Close Controls", exact: true }).selector);
    await expect
      .poll(() => document.querySelector<HTMLElement>(".viewer__json-scroll")?.clientHeight)
      .toBeGreaterThan(0);
    const prefix = kind === "file" ? "/api/viewer" : "/api/viewer/database";
    _expectRequests(requests, `${prefix}/query/run`, kind === "file" ? 0 : 1);
    _expectRequests(requests, `${prefix}/query/apply`, kind === "file" ? 1 : 0);
    _expectRequests(requests, `${prefix}/query/export/csv`, 1);
    _expectSessionRequests(requests);
  },
);

it("shows a failed saved-view action in Controls and retains one notice after closing", async () => {
  const requests = await _openReader("database");
  const grid = page.getByRole("grid", { name: "" }).element();
  const path = "/api/viewer/database/mobile-analytics/shared-views/copy-private";
  worker.use(
    http.post(path, ({ request }) => {
      expect(request.headers.get("Authorization")).toBe(`Bearer ${TOKEN}`);
      return HttpResponse.json({ detail: "Fixture copy failed." }, { status: 503 });
    }),
  );
  await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
  await commands.mobileTap(page.getByRole("button", { name: "Copy to Private", exact: true }).selector);
  const dialog = page.getByRole("dialog", { name: "Controls", exact: true });
  await expect.element(dialog.getByRole("alert")).toHaveTextContent("Fixture copy failed.");
  expect(document.querySelectorAll('[role="alert"]')).toHaveLength(1);
  await commands.mobileTap(page.getByRole("button", { name: "Close Controls", exact: true }).selector);
  await expect.element(page.getByRole("alert")).toHaveTextContent("Fixture copy failed.");
  expect(document.querySelectorAll('[role="alert"]')).toHaveLength(1);
  expect(page.getByRole("grid", { name: "" }).element()).toBe(grid);
  _expectRequests(requests, path, 1);
  _expectRequests(requests, "/api/viewer/database/query/run", 1);
});

it("opens file options from their labels and keeps Export readable between phone widths", async () => {
  await _openReader("file", false);
  await mobileViewport(320, 568);
  const heading = page.getByRole("heading", { name: "Query", exact: true }).element();
  const controls = page.getByRole("button", { name: "Controls", exact: true });
  const title = heading.getBoundingClientRect();
  for (const label of ["Controls", "Reset", "Run"]) {
    const button = page.getByRole("button", { name: label, exact: true }).element();
    const bounds = button.getBoundingClientRect();
    expect(bounds.height).toBeGreaterThanOrEqual(44);
    expect(getComputedStyle(button).fontSize).toBe(getComputedStyle(heading).fontSize);
    expect(bounds.top + bounds.height / 2).toBeCloseTo(title.top + title.height / 2, 0);
  }
  await commands.mobileTap(controls.selector);
  const dialog = page.getByRole("dialog", { name: "Controls" });
  for (const label of ["Saved Views", "View", "Theme"]) {
    await commands.mobileTap(dialog.getByText(label, { exact: true }).selector);
    const list = dialog.getByRole("listbox", { name: label, exact: true });
    await expect.element(list).toBeVisible();
    for (const option of list.getByRole("option").elements()) {
      expect(option.getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
    }
    await userEvent.keyboard("{Escape}");
    await expect.element(list).not.toBeInTheDocument();
  }
  for (const width of [360, 390]) {
    await mobileViewport(width, 760);
    const field = dialog.getByRole("combobox", { name: "Export Query Result" }).element();
    const view = dialog.getByRole("combobox", { name: "View", exact: true }).element();
    expect(field.getBoundingClientRect().bottom).toBeLessThan(view.getBoundingClientRect().top);
  }
  await commands.mobileTap(page.getByRole("button", { name: "Close Controls" }).selector);
  await expect.element(controls).toHaveFocus();
});

it("offers large primary controls and restores explorer focus on touch screens", async () => {
  await _openReader("database");
  const controls = page.getByRole("button", { name: "Controls", exact: true }).element();
  for (const label of ["Run", "Reset", "Controls", "Browse DB"]) {
    const button = page.getByRole("button", { name: label, exact: true }).element();
    const bounds = button.getBoundingClientRect();
    expect(bounds.width).toBeGreaterThanOrEqual(44);
    expect(bounds.height).toBeGreaterThanOrEqual(44);
    expect(getComputedStyle(button).fontSize).toBe(getComputedStyle(controls).fontSize);
  }
  const browse = page.getByRole("button", { name: "Browse DB", exact: true });
  const browseBounds = browse.element().getBoundingClientRect();
  const controlsBounds = page.getByRole("button", { name: "Controls", exact: true }).element().getBoundingClientRect();
  const titleBounds = page.getByRole("heading", { level: 1 }).element().getBoundingClientRect();
  const queryBounds = document.querySelector(".viewer__query")!.getBoundingClientRect();
  expect(browseBounds.top).toBeCloseTo(controlsBounds.top);
  expect(browseBounds.right).toBeLessThan(controlsBounds.left);
  expect(titleBounds.top).toBeGreaterThanOrEqual(browseBounds.bottom);
  expect(titleBounds.left).toBeCloseTo(queryBounds.left);
  expect(titleBounds.bottom).toBeLessThan(queryBounds.top);
  await commands.mobileTap(browse.selector);
  const dialog = page.getByRole("dialog", { name: "Database Explorer", exact: true });
  await expect.element(dialog).toBeVisible();
  for (const label of ["Refresh Schema", "Collapse All", "Expand All", "Use Query", "Close Database Explorer"]) {
    const bounds = dialog.getByRole("button", { name: label, exact: true }).element().getBoundingClientRect();
    expect(bounds.width).toBeGreaterThanOrEqual(44);
    expect(bounds.height).toBeGreaterThanOrEqual(44);
  }
  const search = page.getByRole("textbox", { name: "Search Database", exact: true });
  expect(search.element().getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
  await commands.mobileTap(dialog.getByRole("button", { name: "Expand All" }).selector);
  await expect
    .poll(() => dialog.element().querySelector('[data-kind="table"]')?.getBoundingClientRect().height)
    .toBeGreaterThanOrEqual(44);
  const table = dialog.element().querySelector<HTMLElement>('[data-kind="table"]')!;
  await page.elementLocator(table).click({ button: "right" });
  const queryAction = page.getByRole("menuitem", { name: "Query...", exact: true });
  await expect.element(queryAction).toBeVisible();
  expect(queryAction.element().getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
  await commands.mobileTap(search.selector);
  await expect.element(queryAction).not.toBeInTheDocument();
  expect(dialog.element().scrollWidth).toBeLessThanOrEqual(dialog.element().clientWidth);
  await commands.mobileTap(page.getByRole("button", { name: "Close Database Explorer", exact: true }).selector);
  await expect.element(browse).toHaveFocus();
  await commands.mobileTap(browse.selector);
  await expect.element(dialog).toBeVisible();
  const compactTrigger = browse.element();
  await mobileViewport(900, 600);
  await expect.poll(() => compactTrigger.isConnected).toBe(false);
  await commands.mobileTap(page.getByRole("button", { name: "Close Database Explorer", exact: true }).selector);
  await expect.element(browse).toHaveFocus();
  const query = document.querySelector(".viewer__query")!;
  expect(query.getBoundingClientRect().top - browse.element().getBoundingClientRect().bottom).toBeCloseTo(
    parseFloat(getComputedStyle(document.documentElement).fontSize),
  );
  await mobileViewport(1025, 800);
  const collapse = page.getByRole("button", { name: "Collapse Database Pane" });
  await expect.element(collapse).toBeVisible();
  expect(collapse.element().getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
  for (const field of page.getByRole("combobox").elements()) {
    expect(field.getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
  }
  await commands.mobileTap(collapse.selector);
  const expand = page.getByRole("button", { name: "Expand Database Pane" });
  expect(expand.element().getBoundingClientRect().width).toBeGreaterThanOrEqual(44);
  await commands.mobileTap(expand.selector);
  await expect.element(search).toBeVisible();
});

async function _editDraft(editor: ReturnType<typeof page.getByRole>, draft: string): Promise<void> {
  await commands.mobileTap(editor.selector);
  await userEvent.keyboard("{Control>}a{/Control}");
  await userEvent.keyboard(draft);
  await expect.element(editor).toHaveTextContent(draft);
}

async function _openReader(kind: "file" | "database", shared = true): Promise<string[]> {
  const requests: string[] = [];
  const ticket = crypto.randomUUID();
  const observe = ({ request }: { request: Request }) => {
    const path = new URL(request.url).pathname;
    if (path.startsWith("/api/viewer/")) requests.push(`${request.method} ${path}`);
  };
  worker.events.on("request:start", observe);
  onTestFinished(() => worker.events.removeListener("request:start", observe));
  worker.use(
    http.post("/api/viewer/session", async ({ request }) => {
      expect(await request.json()).toEqual({ ticket });
      return HttpResponse.json({ token: TOKEN, expires_at: 4_000_000_000 });
    }),
    http.get("/api/viewer/session", ({ request }) => {
      expect(request.headers.get("Authorization")).toBe(`Bearer ${TOKEN}`);
      return HttpResponse.json({
        team_id: "T-MOBILE",
        user_id: "U-MOBILE",
        ...(kind === "database" ? { kind: "database" } : { file_id: "F-MOBILE" }),
      });
    }),
    ...mswFixtureHandlers(baselineRoutes(kind, "light", { fileShared: shared }), async (request) => {
      expect(request.headers.get("Authorization")).toBe(`Bearer ${TOKEN}`);
      const path = new URL(request.url).pathname;
      if (/\/query\/(rows|json|export\/csv)$/.test(path)) {
        const body: unknown = await request.clone().json();
        expect(body).toHaveProperty("result_id", "mobile-baseline-result");
        expect(body).toHaveProperty("sorts", kind === "file" ? [{ column: "id", direction: "asc" }] : []);
        expect(body).toHaveProperty("filters", {});
      }
      if (/\/query\/(run|apply)$/.test(path)) {
        expect(await request.clone().json()).toMatchObject({
          sql: kind === "file" ? "SELECT * FROM data" : "SELECT * FROM demo.orders",
        });
      }
    }),
  );
  await render(
    <StrictMode>
      <EmbeddedApp ticket={ticket} />
    </StrictMode>,
  );
  await expect.element(page.getByRole("columnheader", { name: /customer_delivery_instructions/ })).toBeVisible();
  return requests;
}

function _expectRequests(requests: string[], path: string, count: number): void {
  expect(requests.filter((request) => request === `POST ${path}`)).toHaveLength(count);
}

function _expectSessionRequests(requests: string[]): void {
  _expectRequests(requests, "/api/viewer/session", 1);
  expect(requests.filter((request) => request === "GET /api/viewer/session")).toHaveLength(1);
  expect(requests.filter((request) => /\/(views|shared-views|preferences)(\/|$)/.test(request))).toEqual([]);
}
