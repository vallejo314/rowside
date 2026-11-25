import { chooseControl } from "../../test-support/chooseControl";
import { StrictMode } from "react";
import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, beforeEach, expect, inject, it, onTestFinished } from "vitest";
import { commands, page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { App } from "../App";
import { createHostedApi } from "../api/hostedApi";
import { queryRunResponseFactory } from "../api/testFactories";
import { EXPIRED_RESULT_MESSAGE } from "../api/responses";
import type { SavedViewDefinition, SharedViewTarget } from "./types";
import { savedViewFactory } from "./testFactories";
import { baselineRoutes } from "../../test-support/mobile/baselineFixtures";
import { mswFixtureHandlers } from "../../test-support/mobile/mswFixtures";
import { mobileViewport } from "../../test-support/mobile/viewport";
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

it("keeps a long Saved Views picker bounded, full-width and selectable with touch", async () => {
  const fixture = await _openViews(80);
  await _controls();
  const selector = page.getByRole("combobox", { name: "Saved Views", exact: true });
  const field = selector.element().closest<HTMLElement>(".saved-views__field")!;
  const group = field.parentElement!;
  expect(field.getBoundingClientRect().width).toBeGreaterThan(group.getBoundingClientRect().width * 0.95);
  await commands.mobileTap(selector.selector);
  const list = page.getByRole("listbox", { name: "Saved Views", exact: true });
  await expect.element(list).toBeVisible();
  expect(list.element().getBoundingClientRect().height).toBeLessThanOrEqual(240);
  expect(list.element().getBoundingClientRect().bottom).toBeLessThanOrEqual(innerHeight);
  const last = fixture.extraViews.at(-1)!;
  await commands.mobileTap(page.getByRole("option", { name: last.name, exact: true }).selector);
  await expect.element(selector).toHaveValue(last.name);
  await commands.mobileTap(selector.selector);
  await commands.mobileTap(page.getByRole("option", { name: last.name, exact: true }).selector);
  expect(fixture.applies).toHaveLength(2);
});

it("keeps private drafts through reflow, opens the current shared revision, and recovers a deleted view", async () => {
  const response = _deferred<SharedViewTarget>();
  const fixture = await _openViews();
  let sharedReads = 0;
  worker.use(
    http.get(`/api/viewer/shared-views/${fixture.shared.id}`, async () => {
      sharedReads++;
      return HttpResponse.json(
        sharedReads === 1 ? await response.promise : { source: fixture.shared.definition.source, view: null },
      );
    }),
  );
  try {
    const editor = page.getByRole("textbox", { name: "SQL query", exact: true });
    await commands.mobileTap(editor.selector);
    await userEvent.keyboard("{Control>}a{/Control}SELECT 3 AS id FROM data");
    const grid = page.getByRole("grid", { name: "" }).element();
    await _controls();
    const name = page.getByRole("textbox", { name: "View Name", exact: true });
    await name.fill("Private name draft");
    await _closeControls();
    await mobileViewport(900, 375);
    await _controls();
    await expect.element(name).toHaveValue("Private name draft");
    await expect.element(editor).toHaveTextContent("SELECT 3 AS id FROM data");
    expect(page.getByRole("grid", { name: "" }).element()).toBe(grid);
    expect(fixture.applies).toHaveLength(1);
    expect(fixture.runs).toEqual([]);

    const selector = page.getByRole("combobox", { name: "Saved Views", exact: true });
    await chooseControl(selector, `shared:${fixture.shared.id}`);
    await expect.poll(() => sharedReads).toBe(1);
    const { viewport } = inject("mobileProfile");
    await mobileViewport(viewport.width, viewport.height);
    const current = {
      ...fixture.shared,
      revision: 2,
      name: "Current Team Orders",
      definition: { ...fixture.shared.definition, sql: "SELECT 2 AS id FROM data" },
    };
    response.resolve({ source: current.definition.source, view: current });
    await expect.element(selector).toHaveValue(current.name);
    await expect.element(name).toHaveValue(current.name);
    await expect.element(editor).toHaveTextContent(current.definition.sql);
    expect(fixture.applies).toEqual([fixture.privateView.definition, current.definition]);
    await _closeControls();
    await expect.element(page.getByRole("gridcell", { name: "2", exact: true })).toBeVisible();
    await _controls();
    await chooseControl(selector, "");
    await chooseControl(selector, `shared:${current.id}`);
    await expect.element(selector).toHaveValue("New View");
    await expect.element(page.getByRole("alert")).toHaveTextContent("This shared view was deleted.");
    expect(document.querySelectorAll('[role="alert"]')).toHaveLength(1);
    await _closeControls();
    await expect.element(page.getByRole("gridcell", { name: "1", exact: true })).toBeVisible();
    await expect.element(editor).toHaveTextContent("SELECT * FROM data");
    await expect.element(page.getByRole("alert")).toHaveTextContent("This shared view was deleted.");
    expect(document.querySelectorAll('[role="alert"]')).toHaveLength(1);
    await mobileViewport(900, 375);
    expect(sharedReads).toBe(2);
    expect(fixture.runs).toEqual(["SELECT * FROM data"]);
    expect(fixture.applies).toHaveLength(2);
    expect(
      fixture.requests.filter((request) => /\/(views|shared-views)\//.test(request) && request.startsWith("POST")),
    ).toEqual([]);
  } finally {
    response.resolve({ source: fixture.shared.definition.source, view: fixture.shared });
  }
});

it.each([
  { status: 401, message: "The viewer session expired. Reopen the Rowside card in Slack." },
  { status: 409, message: "This shared view changed. Open it again before continuing." },
  { status: 410, message: EXPIRED_RESULT_MESSAGE },
])("shows one $status notice and keeps the prior draft and result", async ({ status, message }) => {
  const fixture = await _openViews();
  let reads = 0;
  worker.use(
    http.get(`/api/viewer/shared-views/${fixture.shared.id}`, () => {
      reads++;
      return status === 410
        ? HttpResponse.json({ source: fixture.shared.definition.source, view: fixture.shared })
        : HttpResponse.json({ detail: message }, { status });
    }),
    ...(status === 410
      ? [
          http.post("/api/viewer/query/apply", () =>
            HttpResponse.json({ detail: "Expired fixture result" }, { status }),
          ),
        ]
      : []),
  );
  const editor = page.getByRole("textbox", { name: "SQL query", exact: true });
  await commands.mobileTap(editor.selector);
  await userEvent.keyboard("{Control>}a{/Control}SELECT 9 AS id FROM data");
  const grid = page.getByRole("grid", { name: "" }).element();
  await _controls();
  const name = page.getByRole("textbox", { name: "View Name", exact: true });
  await name.fill("Keep this name draft");
  await chooseControl(page.getByRole("combobox", { name: "Saved Views", exact: true }), `shared:${fixture.shared.id}`);
  await expect.element(page.getByRole("alert")).toHaveTextContent(message);
  expect(document.querySelectorAll('[role="alert"]')).toHaveLength(1);
  await expect.element(name).toHaveValue("Keep this name draft");
  await _closeControls();
  await mobileViewport(900, 375);
  await expect.element(page.getByRole("alert")).toHaveTextContent(message);
  expect(document.querySelectorAll('[role="alert"]')).toHaveLength(1);
  await expect.element(editor).toHaveTextContent("SELECT 9 AS id FROM data");
  expect(page.getByRole("grid", { name: "" }).element()).toBe(grid);
  await expect.element(page.getByRole("gridcell", { name: "1", exact: true })).toBeVisible();
  expect(reads).toBe(1);
  expect(fixture.runs).toEqual([]);
});

async function _openViews(extraCount = 0) {
  const privateView = savedViewFactory.build({ name: "Private Orders" });
  const shared = savedViewFactory.build({ kind: "shared", name: "Cached Team Orders" });
  const extraViews = Array.from({ length: extraCount }, (_, index) =>
    savedViewFactory.build({ name: `Saved Orders ${index + 1}` }),
  );
  const result = queryRunResponseFactory.build({ result_id: "9".repeat(32) });
  const applies: SavedViewDefinition[] = [];
  const runs: string[] = [];
  const requests: string[] = [];
  const observe = ({ request }: { request: Request }) => {
    if (new URL(request.url).pathname.startsWith("/api/viewer/")) {
      expect(request.headers.get("Authorization")).toBe("Bearer synthetic-mobile-views");
      requests.push(`${request.method} ${new URL(request.url).pathname}`);
    }
  };
  worker.events.on("request:start", observe);
  onTestFinished(() => worker.events.removeListener("request:start", observe));
  worker.use(
    http.get("/api/viewer/state", () =>
      HttpResponse.json({
        scope: { team_id: "T1", user_id: "U1", file_id: privateView.definition.source.file_id },
        preferences: { theme: "light", revision: 0 },
        views: [privateView, shared, ...extraViews],
        launch: { thread: null, shared_view_id: null },
        initial_view: { source: privateView.definition.source, view: privateView },
      }),
    ),
    http.get("/api/viewer/schema", () => HttpResponse.json({ columns: result.block.columns })),
    http.post("/api/viewer/query/apply", async ({ request }) => {
      const definition = (await request.json()) as SavedViewDefinition;
      applies.push(definition);
      return HttpResponse.json({
        ...result,
        result_id: applies.length === 1 ? result.result_id : "a".repeat(32),
        block: { ...result.block, rows: [[applies.length === 1 ? 1 : 2]] },
        dataset: null,
      });
    }),
    http.post("/api/viewer/query/run", async ({ request }) => {
      runs.push(((await request.json()) as { sql: string }).sql);
      return HttpResponse.json({ ...result, result_id: "b".repeat(32) });
    }),
    ...mswFixtureHandlers(
      baselineRoutes("file", "light", { fileShared: false }).filter((route) => route.path === "/api/viewer/source"),
    ),
  );
  await render(
    <StrictMode>
      <App api={createHostedApi("synthetic-mobile-views")} />
    </StrictMode>,
  );
  await expect.element(page.getByRole("gridcell", { name: "1", exact: true })).toBeVisible();
  return { privateView, shared, extraViews, applies, runs, requests };
}

async function _controls(): Promise<void> {
  await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
}

async function _closeControls(): Promise<void> {
  await commands.mobileTap(page.getByRole("button", { name: "Close Controls", exact: true }).selector);
}

function _deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((complete) => {
    resolve = complete;
  });
  return { promise, resolve };
}
