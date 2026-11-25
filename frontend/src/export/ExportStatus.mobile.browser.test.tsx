import { chooseControl } from "../../test-support/chooseControl";
import { StrictMode } from "react";
import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { afterAll, afterEach, beforeAll, beforeEach, expect, inject, it, onTestFinished, vi } from "vitest";
import { commands, page } from "vitest/browser";
import { render } from "vitest-browser-react";
import { EmbeddedApp } from "../embed/EmbeddedApp";
import { EXPIRED_EXPORT_MESSAGE } from "./usePreparedExport";
import { baselineRoutes } from "../../test-support/mobile/baselineFixtures";
import { mswFixtureHandlers } from "../../test-support/mobile/mswFixtures";
import { mobileViewport } from "../../test-support/mobile/viewport";
import "@mantine/core/styles.css";
import "../styles.css";

const worker = setupWorker();
const TOKEN = "synthetic-mobile-export";

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
beforeEach(async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
});
afterEach(() => {
  worker.resetHandlers();
  vi.restoreAllMocks();
});
afterAll(() => worker.stop());

it.each(["file", "database"] as const)(
  "keeps manual copy usable and regenerates an expired %s export without rerunning SQL",
  async (kind) => {
    vi.spyOn(document, "execCommand").mockReturnValue(false);
    const writeText = vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("Clipboard blocked"));
    const { exports, requests } = await _openReader(kind);
    const controls = page.getByRole("button", { name: "Controls", exact: true });
    await commands.mobileTap(controls.selector);
    const format = page.getByRole("combobox", { name: "Export Query Result", exact: true });
    await chooseControl(format, "csv");
    const link = page.getByRole("textbox", { name: "CSV download link", exact: true });
    await expect.element(link).toBeVisible();
    const input = link.element() as HTMLInputElement;
    const url = input.value;
    const copy = page.getByRole("button", { name: "Copy Link", exact: true });
    await commands.mobileTap(copy.selector);
    await expect
      .element(page.getByRole("alert"))
      .toHaveTextContent("Automatic copy was blocked. Copy the selected link, then paste it into a browser tab.");
    await expect.element(link).toHaveFocus();
    expect([input.selectionStart, input.selectionEnd]).toEqual([0, url.length]);
    expect(input.readOnly).toBe(true);
    expect(writeText).toHaveBeenCalledExactlyOnceWith(url);
    expect(document.querySelectorAll('[role="alert"]')).toHaveLength(1);
    const target = copy.element().getBoundingClientRect();
    expect(target.width).toBeGreaterThanOrEqual(44);
    expect(target.height).toBeGreaterThanOrEqual(44);
    await commands.mobileTap(page.getByRole("button", { name: "Close Controls", exact: true }).selector);
    await mobileViewport(900, 375);
    await commands.mobileTap(controls.selector);
    await expect.element(link).toHaveValue(url);
    expect(exports).toHaveLength(1);
    await expect.element(page.getByRole("alert")).toHaveTextContent(EXPIRED_EXPORT_MESSAGE);
    expect(page.getByRole("textbox", { name: "CSV download link", exact: true }).query()).toBeNull();
    expect(document.querySelectorAll('[role="alert"]')).toHaveLength(1);
    await chooseControl(format, "csv");
    await expect.element(link).toBeVisible();
    expect((link.element() as HTMLInputElement).value).not.toBe(url);
    const expectedExport = {
      result_id: "mobile-baseline-result",
      sorts: [],
      filters: {},
      ...(kind === "database" ? { resource_id: "mobile-analytics" } : {}),
    };
    expect(exports).toEqual([expectedExport, expectedExport]);
    expect(page.getByRole("alert").query()).toBeNull();
    const prefix = kind === "file" ? "/api/viewer" : "/api/viewer/database";
    expect(requests.filter((request) => request === `POST ${prefix}/query/run`)).toHaveLength(kind === "file" ? 0 : 1);
    expect(requests.filter((request) => request === `POST ${prefix}/query/apply`)).toHaveLength(
      kind === "file" ? 1 : 0,
    );
    expect(requests.filter((request) => request.includes("/download/"))).toEqual([]);
    expect(requests.filter((request) => request === "POST /api/viewer/session")).toHaveLength(1);
    expect(requests.filter((request) => request === "GET /api/viewer/session")).toHaveLength(1);
  },
);

async function _openReader(kind: "file" | "database") {
  const ticket = crypto.randomUUID();
  const prefix = kind === "file" ? "/api/viewer" : "/api/viewer/database";
  const exports: unknown[] = [];
  const requests: string[] = [];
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
        ...(kind === "file" ? { file_id: "F-MOBILE" } : { kind }),
      });
    }),
    http.post(`${prefix}/query/export/csv`, async ({ request }) => {
      expect(request.headers.get("Authorization")).toBe(`Bearer ${TOKEN}`);
      exports.push(await request.json());
      return HttpResponse.json({
        download_path: `${prefix}/query/download/csv/synthetic-mobile-${exports.length}`,
        expires_in_seconds: exports.length === 1 ? 3 : 120,
      });
    }),
    ...mswFixtureHandlers(baselineRoutes(kind, "light")),
  );
  await render(
    <StrictMode>
      <EmbeddedApp ticket={ticket} />
    </StrictMode>,
  );
  await expect.element(page.getByRole("gridcell", { name: "9007199254740993", exact: true })).toBeVisible();
  return { exports, requests };
}
