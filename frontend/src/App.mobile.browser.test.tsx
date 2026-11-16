import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { afterAll, beforeAll, expect, it } from "vitest";
import { commands, page } from "vitest/browser";
import { render } from "vitest-browser-react";
import { App } from "./App";
import { createHostedApi } from "./api/hostedApi";
import { baselineRoutes } from "../test-support/mobile/baselineFixtures";
import { mswFixtureHandlers } from "../test-support/mobile/mswFixtures";
import { mobileViewport } from "../test-support/mobile/viewport";
import "@mantine/core/styles.css";
import "./styles.css";

const worker = setupWorker();

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
afterAll(() => worker.stop());

it("wraps a long source error and keeps Retry Source reachable in short viewports", async () => {
  let attempts = 0;
  worker.use(
    http.get("/api/viewer/source", () => {
      attempts++;
      return HttpResponse.json({ detail: `Fixture source is unavailable: ${"x".repeat(350)}` }, { status: 503 });
    }),
    ...mswFixtureHandlers(baselineRoutes("file", "light", { fileShared: false })),
  );
  await render(<App api={createHostedApi("synthetic-source-error")} />);
  await expect.element(page.getByRole("alert")).toBeVisible();
  for (const size of [
    { width: 320, height: 568 },
    { width: 900, height: 375 },
  ]) {
    await mobileViewport(size.width, size.height);
    const main = document.querySelector<HTMLElement>("main.viewer")!;
    expect(main.scrollWidth).toBeLessThanOrEqual(main.clientWidth);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(innerWidth);
    const retry = page.getByRole("button", { name: "Retry Source", exact: true });
    const before = attempts;
    await commands.mobileTap(retry.selector);
    await expect.poll(() => attempts).toBe(before + 1);
    await expect.element(page.getByRole("alert")).toBeVisible();
    const rect = retry.element().getBoundingClientRect();
    expect(rect.top).toBeGreaterThanOrEqual(0);
    expect(rect.bottom).toBeLessThanOrEqual(innerHeight);
  }
});
