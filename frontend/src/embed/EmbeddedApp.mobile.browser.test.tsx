import { StrictMode } from "react";
import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, beforeEach, expect, inject, it, onTestFinished } from "vitest";
import { commands, page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { baselineRoutes } from "../../test-support/mobile/baselineFixtures";
import { mswFixtureHandlers } from "../../test-support/mobile/mswFixtures";
import { EmbeddedApp } from "./EmbeddedApp";
import "@mantine/core/styles.css";
import "../styles.css";

const worker = setupWorker();
const TOKEN = "synthetic-mobile-session";
const SHARED_ID = `shared:${"a".repeat(32)}`;

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
beforeEach(async () => {
  const profile = inject("mobileProfile");
  await page.viewport(profile.viewport.width, profile.viewport.height);
  expect({ width: innerWidth, height: innerHeight }).toEqual(profile.viewport);
  expect(devicePixelRatio).toBe(profile.deviceScaleFactor);
  expect(navigator.maxTouchPoints).toBeGreaterThan(0);
  expect(navigator.userAgent).toContain("Android");
  expect(matchMedia("(pointer: coarse)").matches).toBe(true);
  expect(matchMedia("(max-width: 48rem)").matches).toBe(true);
});
afterEach(() => worker.resetHandlers());
afterAll(() => worker.stop());

it.each([
  { label: "a file", shared: false },
  { label: "a shared file", shared: true },
])("preserves $label across Controls and viewport changes", async ({ shared }) => {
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
  await expect
    .element(page.getByRole("combobox", { name: "Saved Views", exact: true }))
    .toHaveValue(shared ? SHARED_ID : "");
  await userEvent.selectOptions(page.getByRole("combobox", { name: "Export Query Result", exact: true }), "csv");
  const link = page.getByRole("textbox", { name: "CSV download link", exact: true });
  await expect.element(link).toBeVisible();
  const url = (link.element() as HTMLInputElement).value;
  await userEvent.keyboard("{Escape}");

  const stableRequests = [...requests];
  const { viewport } = inject("mobileProfile");
  await page.viewport(viewport.height, viewport.width);
  await expect.element(editor).toHaveTextContent(draft);
  await expect.element(id).toHaveAttribute("aria-sort", "ascending");
  expect(page.getByRole("grid", { name: "" }).element()).toBe(grid);
  await expect.element(link).toHaveValue(url);
  await page.viewport(viewport.width, viewport.height);
  await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
  await expect
    .element(page.getByRole("combobox", { name: "Saved Views", exact: true }))
    .toHaveValue(shared ? SHARED_ID : "");
  await expect.element(link).toHaveValue(url);
  expect(requests).toEqual(stableRequests);

  await userEvent.selectOptions(page.getByRole("combobox", { name: "View", exact: true }), "json");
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
  await expect
    .element(page.getByRole("combobox", { name: "Database Source", exact: true }))
    .toHaveValue("mobile-analytics");
  await expect.element(page.getByRole("combobox", { name: "Saved Views", exact: true })).toHaveValue(SHARED_ID);
  const grid = page.getByRole("grid", { name: "" }).element();
  const draft = "SELECT status FROM demo.orders LIMIT 7";
  await _editDraft(editor, draft);
  await commands.mobileTap(page.getByRole("button", { name: "Browse Database", exact: true }).selector);
  const search = page.getByRole("textbox", { name: "Search Database", exact: true });
  await search.fill("orders");
  await userEvent.keyboard("{Escape}");
  const stableRequests = [...requests];
  await page.viewport(900, 375);
  await expect.element(editor).toHaveTextContent(draft);
  expect(page.getByRole("grid", { name: "" }).element()).toBe(grid);
  await commands.mobileTap(page.getByRole("button", { name: "Browse Database", exact: true }).selector);
  await expect.element(search).toHaveValue("orders");
  await userEvent.keyboard("{Escape}");
  expect(requests).toEqual(stableRequests);
  await userEvent.selectOptions(page.getByRole("combobox", { name: "Result View", exact: true }), "json");
  await expect.poll(() => document.querySelector(".viewer__json-scroll")?.textContent).toContain("9007199254740993");
  await expect.element(editor).toHaveTextContent(draft);
  _expectRequests(requests, "/api/viewer/database/query/run", 1);
  _expectRequests(requests, "/api/viewer/database/query/json", 1);
  _expectSessionRequests(requests);
  expect(page.getByRole("alert").query()).toBeNull();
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
