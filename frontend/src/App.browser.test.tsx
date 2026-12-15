import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { chooseControl } from "../test-support/chooseControl";
import { baselineRoutes } from "../test-support/mobile/baselineFixtures";
import { mswFixtureHandlers } from "../test-support/mobile/mswFixtures";
import { App } from "./App";
import { createHostedApi } from "./api/hostedApi";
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

function _expectReadable(result: Element, content: Element) {
  const pane = result.getBoundingClientRect();
  const row = content.getBoundingClientRect();
  expect(row.height).toBeGreaterThan(0);
  expect(row.top).toBeGreaterThanOrEqual(Math.max(0, pane.top));
  expect(row.bottom).toBeLessThanOrEqual(Math.min(innerHeight, pane.bottom));
}
