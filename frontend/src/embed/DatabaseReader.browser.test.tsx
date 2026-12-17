import { getGridApi } from "ag-grid-community";
import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, expect, it, onTestFinished } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import type { QueryRunBody, QueryRowsRequest } from "../api/types";
import type { DatabaseLaunch } from "../database/types";
import { readingJsonPage, readingRows } from "../../test-support/mobile/readingFixtures";
import { chooseControl } from "../../test-support/chooseControl";
import { DatabaseReader } from "./DatabaseReader";
import { createDatabaseRecovery, recoveryRevision } from "./databaseRecovery";
import { readJsonPosition } from "../json/useJsonPosition";
import "@mantine/core/styles.css";
import "../styles.css";

const worker = setupWorker();

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
afterEach(() => worker.resetHandlers());
afterAll(() => worker.stop());

it("resumes both reading positions and preserves the draft on a regular desktop launch", async () => {
  await page.viewport(1280, 800);
  const scope = { team_id: "T-DESKTOP", user_id: "U-DESKTOP" };
  const resource = { id: "desktop-source", kind: "postgres", label: "Desktop Source" } as const;
  const launch: DatabaseLaunch = {
    resource_id: null,
    initial_view: null,
    launch: { thread: null, message: { channel_id: "C-DESKTOP", message_ts: "2.002" }, shared_view_id: null },
  };
  const expires_at = Math.floor(Date.now() / 1000) + 600;
  const old = { reference: "a".repeat(64), expires_at };
  const fresh = { reference: "b".repeat(64), expires_at };
  const store = createDatabaseRecovery(scope, launch, old)!;
  const execution = recoveryRevision();
  store.writeSelection({ revision: execution, value: resource });
  store.writeDraft(resource, { revision: execution, value: "SELECT unfinished WHERE" });
  store.writeResult(resource, {
    revision: execution,
    value: {
      execution,
      definition: {
        sql: "SELECT previous",
        grid: { sorts: [], filters: {} },
        columns: [],
        mode: "table",
        tablePosition: { row: 64, column: null },
        jsonPosition: { row: 32, offset: 0.35 },
        pagePosition: null,
      },
    },
  });
  onTestFinished(() => {
    for (const key of Object.keys(localStorage)) if (key.includes(scope.team_id)) localStorage.removeItem(key);
  });

  const runs: QueryRunBody[] = [];
  const jsonReads: QueryRowsRequest[] = [];
  let expireJson = false;
  worker.use(
    http.get("/api/viewer/database/launch", () => HttpResponse.json(launch)),
    http.get("/api/viewer/database/resources", () => HttpResponse.json([resource])),
    http.get("/api/viewer/database/:resource/catalog", () => HttpResponse.json({ columns: [] })),
    http.get("/api/viewer/database/:resource/state", () => HttpResponse.json({ views: [], initial_view: null })),
    http.post("/api/viewer/database/query/run", async ({ request }) => {
      const body = (await request.json()) as QueryRunBody;
      runs.push(body);
      return HttpResponse.json({
        result_id: String(runs.length).repeat(32),
        block: readingRows(body.start_row, body.end_row),
      });
    }),
    http.post("/api/viewer/database/query/rows", async ({ request }) => {
      const body = (await request.json()) as QueryRowsRequest;
      return HttpResponse.json(readingRows(body.start_row, body.end_row));
    }),
    http.post("/api/viewer/database/query/json", async ({ request }) => {
      if (expireJson) return HttpResponse.json({ detail: { code: "expired_result" } }, { status: 410 });
      const body = (await request.json()) as QueryRowsRequest;
      jsonReads.push(body);
      return HttpResponse.json(readingJsonPage(body.start_row, body.end_row));
    }),
  );

  await render(<DatabaseReader token="desktop" scope={scope} recovery={fresh} />);
  const resume = page.getByRole("button", { name: "Resume Result", exact: true });
  await expect.element(resume).toBeEnabled();
  expect(runs).toHaveLength(0);
  await resume.click();
  const grid = page.getByRole("grid");
  await expect.element(grid).toBeVisible();
  const api = getGridApi(grid.element())!;
  const leadingRow = () => {
    const first = api.getDisplayedRowAtIndex(api.getFirstDisplayedRowIndex());
    return first?.rowHeight ? Math.floor(api.getVerticalPixelRange().top / first.rowHeight) : 0;
  };
  await expect.poll(leadingRow).toBe(64);
  expect(runs).toHaveLength(1);
  expect(runs[0]).toMatchObject({ sql: "SELECT previous", start_row: 50 });
  const mode = page.getByRole("combobox", { name: "Result View", exact: true });
  await chooseControl(mode, "json");
  await expect
    .poll(() => {
      const viewport = document.querySelector<HTMLElement>(".viewer__json-scroll");
      return viewport && readJsonPosition(viewport)?.row;
    })
    .toBe(32);
  expect(jsonReads[0].start_row).toBe(25);
  const start = page.getByRole("button", { name: "Start From Beginning", exact: true });
  await expect.element(start).toBeVisible();
  (start.element() as HTMLElement).focus();
  await userEvent.keyboard("{Enter}");
  const resumedStore = createDatabaseRecovery(scope, launch, fresh)!;
  await expect
    .poll(() => resumedStore.readResult(resource)?.value.definition?.jsonPosition)
    .toEqual({ row: 0, offset: 0 });
  await chooseControl(mode, "table");
  await expect.element(grid).toBeVisible();
  await expect.poll(leadingRow).toBe(64);
  await expect
    .element(page.getByRole("textbox", { name: "SQL query", exact: true }))
    .toHaveTextContent("SELECT unfinished WHERE");
  expect(runs).toHaveLength(1);

  expireJson = true;
  await chooseControl(mode, "json");
  await expect.element(resume).toBeEnabled();
  await expect.element(page.getByRole("alert")).toHaveTextContent("This SQL result expired.");
  expireJson = false;
  await resume.click();
  await expect.element(page.getByRole("region", { name: "SQL result as JSON" })).toBeVisible();
  await expect
    .element(page.getByRole("textbox", { name: "SQL query", exact: true }))
    .toHaveTextContent("SELECT unfinished WHERE");
  expect(runs.map(({ sql }) => sql)).toEqual(["SELECT previous", "SELECT previous"]);
});
