import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, expect, it } from "vitest";
import { commands, page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { App } from "../../src/App";
import { createHostedApi } from "../../src/api/hostedApi";
import { DatabaseReader } from "../../src/embed/DatabaseReader";
import { COMPACT_QUERY } from "../../src/viewer/compactReader";
import { chooseControl } from "../chooseControl";
import { baselineRoutes, type BaselineKind, type BaselineTheme } from "./baselineFixtures";
import { mswFixtureHandlers } from "./mswFixtures";
import "@mantine/core/styles.css";
import "../../src/styles.css";

const worker = setupWorker();
const cases = (["file", "database", "workbook"] as const).flatMap((kind) =>
  (["light", "dark"] as const).map((theme) => ({ kind, theme })),
);

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
afterEach(() => worker.resetHandlers());
afterAll(() => worker.stop());

it.each(cases)("captures $kind in $theme", async ({ kind, theme }) => {
  const requests: string[] = [];
  worker.use(
    ...mswFixtureHandlers(baselineRoutes(kind, theme), (request) => {
      requests.push(`${request.method} ${new URL(request.url).pathname}`);
    }),
  );
  await render(
    kind === "database" ? (
      <DatabaseReader token="synthetic-mobile-baseline" />
    ) : (
      <App api={createHostedApi(`synthetic-${kind}-${theme}`)} />
    ),
  );
  if (kind === "workbook") {
    await expect
      .element(page.getByRole("gridcell", { name: "Awaiting International Reconciliation", exact: true }))
      .toBeVisible();
    await _capture(kind, theme, "chooser", requests);
    await _activate(page.getByRole("button", { name: "Preview Selection", exact: true }));
    await expect.element(page.getByRole("button", { name: "Use Selection", exact: true })).toBeEnabled();
    await _capture(kind, theme, "inspection", requests);
    return;
  }
  await expect.element(page.getByRole("columnheader", { name: /customer_delivery_instructions/ })).toBeVisible();
  if (kind === "database") {
    if (matchMedia(COMPACT_QUERY).matches) await _activate(page.getByRole("button", { name: "Controls", exact: true }));
    await chooseControl(page.getByRole("combobox", { name: "Theme", exact: true }), theme);
    if (matchMedia(COMPACT_QUERY).matches) {
      await _capture(kind, theme, "controls", requests);
      await _activate(page.getByRole("button", { name: "Close Controls", exact: true }));
    }
  }
  await expect.poll(() => document.documentElement.dataset.mantineColorScheme).toBe(theme);
  await _capture(kind, theme, "table", requests);

  if (kind === "database") {
    if (!matchMedia("(max-width: 64rem)").matches) return;
    await _activate(page.getByRole("button", { name: "Browse DB", exact: true }));
    await expect.element(page.getByRole("dialog", { name: "Database Explorer", exact: true })).toBeVisible();
    await _capture(kind, theme, "explorer", requests);
    return;
  }
  const filterButton = document.querySelector<HTMLElement>(
    '.ag-header-cell[col-id="status"] .ag-header-cell-filter-button',
  );
  if (!filterButton) throw new Error("Missing status filter button");
  await _activate(page.elementLocator(filterButton));
  await _activate(page.getByRole("button", { name: "Choose Values", exact: true }));
  await expect
    .element(page.getByRole("checkbox", { name: '"Awaiting International Reconciliation"', exact: true }))
    .toBeVisible();
  await _capture(kind, theme, "filter", requests);
  await userEvent.keyboard("{Escape}");

  if (matchMedia(COMPACT_QUERY).matches) {
    await _activate(page.getByRole("button", { name: "Controls", exact: true }));
  }
  await userEvent.selectOptions(page.getByRole("combobox", { name: "Export Query Result", exact: true }), "csv");
  await expect.element(page.getByRole("button", { name: "Copy Link", exact: true })).toBeVisible();
  await _capture(kind, theme, "export", requests);
  await userEvent.selectOptions(page.getByRole("combobox", { name: "View", exact: true }), "json");
  if (matchMedia(COMPACT_QUERY).matches) await userEvent.keyboard("{Escape}");
  await expect.poll(() => document.querySelector(".viewer__json-line-text")?.textContent).toBeDefined();
  await expect.poll(() => document.querySelector(".viewer__json-scroll")?.textContent).toContain("9007199254740993");
  expect(document.querySelector(".viewer__json-scroll")?.textContent).toContain('"customer_delivery_instructions"');
  expect(document.querySelector(".viewer__json-scroll")?.textContent).toContain(
    "Awaiting International Reconciliation",
  );
  await _capture(kind, theme, "json", requests);
});

async function _activate(locator: ReturnType<typeof page.getByRole>): Promise<void> {
  if (navigator.maxTouchPoints > 0) await commands.mobileTap(locator.selector);
  else await locator.click();
}

async function _capture(kind: BaselineKind, theme: BaselineTheme, stage: string, requests: string[]): Promise<void> {
  // Wait for Mantine to apply the opening transform before checking transitions.
  await new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
  await Promise.all(
    document
      .getAnimations()
      .filter((animation) => Number.isFinite(animation.effect?.getComputedTiming().endTime))
      .map((animation) => animation.finished.catch(() => undefined)),
  );
  const rectangles = [
    ...document.querySelectorAll<HTMLElement>(
      "main, header, .viewer__sql-slot, .viewer__query, .viewer__result-pane, .workbook-picker, .ag-grid-viewport, .viewer__json-scroll, [role=dialog], .ag-filter, button, select, input",
    ),
  ]
    .filter((element) => element.checkVisibility())
    .map((element) => {
      const rect = element.getBoundingClientRect();
      return {
        tag: element.tagName,
        className: element.className,
        x: rect.x,
        y: rect.y,
        width: rect.width,
        height: rect.height,
        clientWidth: element.clientWidth,
        scrollWidth: element.scrollWidth,
        clientHeight: element.clientHeight,
        scrollHeight: element.scrollHeight,
        scrollTop: element.scrollTop,
        label: element.getAttribute("aria-label") ?? (element.matches("button") ? element.textContent : null),
      };
    });
  await commands.captureBaseline(`${kind}-${theme}-${stage}`, {
    viewport: { width: innerWidth, height: innerHeight, devicePixelRatio, maxTouchPoints: navigator.maxTouchPoints },
    media: { compact: matchMedia(COMPACT_QUERY).matches, coarse: matchMedia("(pointer: coarse)").matches },
    page: {
      clientWidth: document.documentElement.clientWidth,
      scrollWidth: document.documentElement.scrollWidth,
      scrollHeight: document.documentElement.scrollHeight,
    },
    theme: document.documentElement.dataset.mantineColorScheme,
    rectangles,
    requests: [...requests],
  });
}
