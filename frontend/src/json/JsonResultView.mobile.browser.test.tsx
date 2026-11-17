import { MantineProvider } from "@mantine/core";
import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { afterAll, beforeAll, expect, inject, it } from "vitest";
import { commands, page } from "vitest/browser";
import { render } from "vitest-browser-react";
import type { QueryRowsRequest, ResultViewState } from "../api/types";
import { createHostedApi } from "../api/hostedApi";
import { JsonResultView } from "./JsonResultView";
import { mobileViewport } from "../../test-support/mobile/viewport";
import { FIRST_ID, JSON_RESULT_ID, LONG_VALUE, readingJsonPage } from "../../test-support/mobile/readingFixtures";
import "@mantine/core/styles.css";
import "../styles.css";

const worker = setupWorker();
const GRID: ResultViewState = {
  sorts: [{ column: "id", direction: "asc" }],
  filters: { status: { kind: "values", values: ["Ready"] } },
};

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
afterAll(() => worker.stop());

it("reads a complete wrapped value and loads another JSON page with touch", async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
  const reads: QueryRowsRequest[] = [];
  worker.use(
    http.post("/api/viewer/query/json", async ({ request }) => {
      const body = (await request.json()) as QueryRowsRequest;
      expect(body.result_id).toBe(JSON_RESULT_ID);
      expect(body.sorts).toEqual(GRID.sorts);
      expect(body.filters).toEqual(GRID.filters);
      expect(body.end_row - body.start_row).toBe(25);
      reads.push(body);
      return HttpResponse.json(readingJsonPage(body.start_row, body.end_row));
    }),
  );
  const api = createHostedApi("synthetic-touch-json");
  await render(
    <MantineProvider forceColorScheme="light">
      <main className="viewer viewer--compact viewer--light">
        <div className="viewer__result-pane">
          <JsonResultView resultId={JSON_RESULT_ID} gridState={GRID} visible fetchJson={api.fetchJson} />
        </div>
      </main>
    </MantineProvider>,
  );
  await expect.poll(() => document.querySelector(".viewer__json-record")?.textContent).toContain(LONG_VALUE);
  expect(
    [...document.querySelectorAll(".tok-number")].some((element) => element.textContent === FIRST_ID.toString()),
  ).toBe(true);
  expect(document.querySelector(".viewer__json-record")?.textContent).not.toContain("9007199254740992");
  const scroller = document.querySelector<HTMLElement>(".viewer__json-scroll")!;
  const target = page.elementLocator(scroller);
  let trustedTouches = 0;
  scroller.addEventListener(
    "touchstart",
    (event) => {
      if (event.isTrusted) trustedTouches++;
    },
    { passive: true },
  );
  const tail = page.getByText('"End of row 1"', { exact: true });
  for (let swipe = 0; swipe < 5; swipe++) {
    const bounds = tail.query()?.getBoundingClientRect();
    const view = scroller.getBoundingClientRect();
    if (bounds && bounds.top >= view.top && bounds.bottom <= view.bottom) break;
    const movement = await commands.mobilePan(target.selector, { x: 0, y: 400 });
    expect(movement.after.top).toBeGreaterThan(movement.before.top);
  }
  const tailBounds = tail.element().getBoundingClientRect();
  expect(tailBounds.top).toBeGreaterThanOrEqual(scroller.getBoundingClientRect().top);
  expect(tailBounds.bottom).toBeLessThanOrEqual(scroller.getBoundingClientRect().bottom);
  for (let swipe = 0; swipe < 10 && !reads.some((request) => request.start_row === 25); swipe++) {
    const movement = await commands.mobilePan(target.selector, { x: 0, y: 600 });
    expect(movement.after.top).toBeGreaterThan(movement.before.top);
  }
  await expect.poll(() => reads.some((request) => request.start_row === 25)).toBe(true);
  expect(trustedTouches).toBeGreaterThan(0);
  expect(scroller.scrollWidth).toBeLessThanOrEqual(scroller.clientWidth);
  expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(innerWidth);
  expect(page.getByRole("alert").query()).toBeNull();
});
