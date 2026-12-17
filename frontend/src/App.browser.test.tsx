import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, expect, it, onTestFinished } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { chooseControl } from "../test-support/chooseControl";
import { baselineRoutes } from "../test-support/mobile/baselineFixtures";
import { mswFixtureHandlers } from "../test-support/mobile/mswFixtures";
import { App } from "./App";
import { createHostedApi } from "./api/hostedApi";
import type { QueryRunBody } from "./api/types";
import { draftStorageKeys } from "./viewer/draftKeys";
import type { StoredViewerState } from "./viewer/types";
import "@mantine/core/styles.css";
import "./styles.css";

const worker = setupWorker();

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
afterEach(() => worker.resetHandlers());
afterAll(() => worker.stop());

it.each(["file", "workbook"] as const)("keeps %s results readable in short desktop windows", async (kind) => {
  await page.viewport(1280, 800);
  worker.use(...mswFixtureHandlers(baselineRoutes(kind, "light", { fileShared: false })));
  await render(<App api={createHostedApi("synthetic-short-window")} embedded />);
  if (kind === "workbook") {
    await page.getByRole("button", { name: "Preview Selection" }).click();
    await page.getByRole("button", { name: "Use Selection" }).click();
  }
  const cell = page.getByRole("gridcell", { name: "Awaiting International Reconciliation" });
  await expect.element(cell).toBeVisible();
  await page.getByRole("textbox", { name: "SQL query" }).click();
  await userEvent.keyboard("{End}{Enter}{Enter}{Enter}{Enter}{Enter}{Enter}");
  await page.viewport(1280, 400);
  const main = page.getByRole("main").element();
  await expect.poll(() => main.scrollHeight).toBeGreaterThan(main.clientHeight);
  const table = page.getByRole("region", { name: "SQL query result" }).element();
  table.scrollIntoView({ block: "end" });
  _expectReadable(table, cell.element());

  await chooseControl(page.getByRole("combobox", { name: "View", exact: true }), "json");
  const json = page.getByRole("region", { name: "SQL result as JSON" });
  await expect.element(json).toMatchTextContent(/9007199254740993/);
  json.element().scrollIntoView({ block: "end" });
  const line = json.element().querySelector(".viewer__json-record .viewer__json-line-text")!;
  _expectReadable(json.element(), line);
  const shortHeight = json.element().clientHeight;
  await page.viewport(1280, 800);
  await expect.poll(() => json.element().clientHeight).toBeGreaterThan(shortHeight);
  expect(main.scrollHeight).toBe(main.clientHeight);
});

it("keeps a newer file draft and query ahead of an older reader's resize", async () => {
  await page.viewport(900, 440);
  const routes = baselineRoutes("file", "light", { fileShared: false });
  const state = routes.find((route) => route.path === "/api/viewer/state")!.body as StoredViewerState;
  state.launch = { thread: null, message: { channel_id: "C-RESIZE", message_ts: "1.000" }, shared_view_id: null };
  const runs: string[] = [];
  worker.use(
    ...mswFixtureHandlers(routes, async (request) => {
      if (request.url.endsWith("/query/run")) runs.push(((await request.json()) as QueryRunBody).sql);
    }),
  );
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const grant = (digit: string) => ({ reference: digit.repeat(64), expires_at });
  const key = (digit: string) => draftStorageKeys(state, grant(digit).reference).key;
  onTestFinished(() => {
    for (const digit of ["a", "b", "c"]) localStorage.removeItem(key(digit));
  });
  const first = await render(<App api={createHostedApi("first")} embedded recovery={grant("a")} />);
  await expect.element(page.getByRole("gridcell", { name: "Awaiting International Reconciliation" })).toBeVisible();
  const main = page.getByRole("main").element();
  const saved = () => JSON.parse(localStorage.getItem(key("a"))!);
  main.scrollTop = 37;
  await expect.poll(() => saved().position?.page).toBeGreaterThan(0);
  const original = saved();
  const sql = "SELECT * FROM data LIMIT 1";
  const draft = "SELECT status FROM data WHERE";
  localStorage.setItem(
    key("b"),
    JSON.stringify({ ...original, sql: draft, executed_sql: sql, updated_at: Date.now() }),
  );

  const contentHeight = main.scrollHeight;
  for (const height of [contentHeight - 47, contentHeight - 8, 800, 440]) {
    await page.viewport(900, height);
    await new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
    expect(saved().updated_at).toBe(original.updated_at);
    expect(saved().position.page).toBe(original.position.page);
  }
  expect(main.scrollTop).toBe(37);
  await first.unmount();
  await render(<App api={createHostedApi("reopened")} embedded recovery={grant("c")} />);
  await expect.element(page.getByRole("textbox", { name: "SQL query" })).toHaveTextContent(draft);
  await expect.poll(() => runs).toEqual(["SELECT * FROM data", sql]);
});

function _expectReadable(result: Element, content: Element) {
  const pane = result.getBoundingClientRect();
  const row = content.getBoundingClientRect();
  expect(row.height).toBeGreaterThan(0);
  expect(row.top).toBeGreaterThanOrEqual(Math.max(0, pane.top));
  expect(row.bottom).toBeLessThanOrEqual(Math.min(innerHeight, pane.bottom));
}
