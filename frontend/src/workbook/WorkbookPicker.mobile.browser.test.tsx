import { setupWorker } from "msw/browser";
import { afterAll, beforeAll, expect, inject, it } from "vitest";
import { commands, page } from "vitest/browser";
import { render } from "vitest-browser-react";
import { App } from "../App";
import { createHostedApi } from "../api/hostedApi";
import { baselineRoutes } from "../../test-support/mobile/baselineFixtures";
import { mswFixtureHandlers } from "../../test-support/mobile/mswFixtures";
import { mobileViewport } from "../../test-support/mobile/viewport";
import "@mantine/core/styles.css";
import "../styles.css";

const worker = setupWorker();

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
afterAll(() => worker.stop());

it("keeps workbook control and checkbox-label targets large without page overflow", async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
  const previews: unknown[] = [];
  worker.use(
    ...mswFixtureHandlers(baselineRoutes("workbook", "light"), async (request) => {
      if (request.url.endsWith("/workbook/preview")) previews.push(await request.json());
    }),
  );
  await render(<App api={createHostedApi("synthetic-workbook-targets")} />);
  await expect
    .element(page.getByRole("gridcell", { name: "Awaiting International Reconciliation", exact: true }))
    .toBeVisible();
  for (const control of [
    page.getByRole("combobox", { name: /^Worksheet/ }),
    page.getByRole("combobox", { name: "Table or Range", exact: true }),
    page.getByRole("textbox", { name: "Cell Range", exact: true }),
    page.getByRole("textbox", { name: "Jump to Cell", exact: true }),
    page.getByRole("button", { name: "Preview Selection", exact: true }),
    page.getByRole("button", { name: "Use Selection", exact: true }),
  ]) {
    const bounds = control.element().getBoundingClientRect();
    expect(bounds.width).toBeGreaterThanOrEqual(44);
    expect(bounds.height).toBeGreaterThanOrEqual(44);
  }
  const checkbox = page.getByRole("checkbox", { name: "Show Hidden Worksheets", exact: true });
  const label = (checkbox.element() as HTMLInputElement).labels![0];
  expect(label.getBoundingClientRect().width).toBeGreaterThanOrEqual(44);
  expect(label.getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
  await commands.mobileTap(page.elementLocator(label).selector);
  await expect.element(checkbox).toBeChecked();
  await commands.mobileTap(page.getByText("Worksheet", { exact: true }).selector);
  const sheetOption = page.getByRole("option").first();
  await expect.element(sheetOption).toBeVisible();
  expect(sheetOption.element().getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
  await commands.mobileTap(sheetOption.selector);
  expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(innerWidth);
  const main = document.querySelector<HTMLElement>("main.viewer")!;
  expect(main.scrollWidth).toBeLessThanOrEqual(main.clientWidth);
  const jump = page.getByRole("textbox", { name: "Jump to Cell" });
  const go = page.getByRole("button", { name: "Go", exact: true });
  expect(jump.element().getBoundingClientRect().right).toBeLessThan(go.element().getBoundingClientRect().left);
  await jump.fill("B14");
  await commands.mobileTap(go.selector);
  await expect.poll(() => previews.at(-1)).toMatchObject({ top: 14, left: 2 });
});
