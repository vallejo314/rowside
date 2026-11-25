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
import { savedViewFactory } from "./testFactories";
import type { SavedView, ShareViewRequest } from "./types";
import { baselineRoutes } from "../../test-support/mobile/baselineFixtures";
import { mswFixtureHandlers } from "../../test-support/mobile/mswFixtures";
import { mobileViewport } from "../../test-support/mobile/viewport";
import "@mantine/core/styles.css";
import "../styles.css";

const worker = setupWorker();
const TOKEN = "synthetic-m6-private";
const SHARE_ERROR = `Fixture share failed: ${"x".repeat(220)}`;

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
beforeEach(async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
});
afterEach(() => worker.resetHandlers());
afterAll(() => worker.stop());

it("keeps nested Share drafts and focus through viewport changes, Escape and Cancel", async () => {
  const { shares, requests } = await _openPrivate();
  const controls = page.getByRole("button", { name: "Controls", exact: true });
  await commands.mobileTap(controls.selector);
  const trigger = page.getByRole("button", { name: "View Actions", exact: true });
  for (const action of ["Escape", "Cancel", "Close Share View"]) {
    await _openShare(trigger);
    const name = page.getByRole("textbox", { name: "Shared View Name", exact: true });
    await expect.element(name).toHaveFocus();
    await name.fill("A mobile draft");
    const input = name.element();
    await mobileViewport(900, 375);
    expect(name.element()).toBe(input);
    await expect.element(name).toHaveValue("A mobile draft");
    await expect.element(name).toHaveFocus();
    const dialog = page.getByRole("dialog", { name: "Share View", exact: true });
    for (const label of ["Cancel", "Share", "Close Share View"])
      _expectTarget(dialog.getByRole("button", { name: label, exact: true }));
    _expectTarget(name);
    if (action === "Escape") await userEvent.keyboard("{Escape}");
    else await commands.mobileTap(dialog.getByRole("button", { name: action, exact: true }).selector);
    await expect.element(page.getByRole("dialog", { name: "Controls", exact: true })).toBeVisible();
    await expect.element(trigger).toHaveFocus();
  }
  expect(shares).toHaveLength(0);
  expect(requests.filter((request) => request === "POST /api/viewer/query/apply")).toHaveLength(1);
  expect(requests.filter((request) => request === "POST /api/viewer/query/run")).toHaveLength(0);
  await commands.mobileTap(page.getByRole("button", { name: "Close Controls", exact: true }).selector);
  await expect.element(controls).toHaveFocus();
});

it.each(["tap", "keyboard"] as const)(
  "keeps a long failed Share dialog usable and restores form focus after %s submission",
  async (method) => {
    const { shares } = await _openPrivate();
    await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
    const trigger = page.getByRole("button", { name: "View Actions", exact: true });
    await _openShare(trigger);
    const name = page.getByRole("textbox", { name: "Shared View Name", exact: true });
    await name.fill("Name for retry");
    await mobileViewport(900, 375);
    const dialog = page.getByRole("dialog", { name: "Share View", exact: true });
    const share = dialog.getByRole("button", { name: "Share", exact: true });
    let initiating: Element | null = null;
    const capture = () => {
      initiating = document.activeElement;
    };
    document.addEventListener("submit", capture, true);
    onTestFinished(() => document.removeEventListener("submit", capture, true));
    if (method === "keyboard") await userEvent.keyboard("{Enter}");
    else await commands.mobileTap(share.selector);
    await expect.element(dialog.getByRole("alert")).toHaveTextContent(SHARE_ERROR);
    expect(page.getByRole("alert").elements()).toHaveLength(1);
    const expected = initiating === name.element() ? name : share;
    await expect.element(expected).toHaveFocus();
    expect(shares).toHaveLength(1);
    expect(shares[0].name).toBe("Name for retry");
    expect(dialog.element().scrollWidth).toBeLessThanOrEqual(dialog.element().clientWidth);
    expect(dialog.element().scrollHeight).toBeGreaterThan(dialog.element().clientHeight);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(innerWidth);
    const close = dialog.getByRole("button", { name: "Close Share View", exact: true });
    _expectTarget(close);
    const bounds = close.element().getBoundingClientRect();
    expect(bounds.top).toBeGreaterThanOrEqual(0);
    expect(bounds.bottom).toBeLessThanOrEqual(innerHeight);
    const cancel = dialog.getByRole("button", { name: "Cancel", exact: true });
    cancel.element().scrollIntoView({ block: "nearest" });
    expect(cancel.element().getBoundingClientRect().bottom).toBeLessThanOrEqual(innerHeight);
    await commands.mobileTap(cancel.selector);
    await expect.element(trigger).toHaveFocus();
    await expect.element(page.getByRole("alert")).toHaveTextContent(SHARE_ERROR);
    expect(page.getByRole("alert").elements()).toHaveLength(1);
    await commands.mobileTap(page.getByRole("button", { name: "Close Controls", exact: true }).selector);
    await expect.element(page.getByRole("alert")).toHaveTextContent(SHARE_ERROR);
    await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
    await _openShare(trigger);
    await expect.element(name).toHaveValue("Name for retry");
    await commands.mobileTap(page.getByRole("button", { name: "Share", exact: true }).selector);
    await expect.poll(() => shares.length).toBe(2);
    await expect
      .element(page.getByRole("dialog", { name: "Share View", exact: true }).getByRole("alert"))
      .toHaveTextContent(SHARE_ERROR);
    expect(page.getByRole("alert").elements()).toHaveLength(1);
    expect(shares[1].operation_id).toBe(shares[0].operation_id);
    await mobileViewport(1280, 800);
    await expect.element(page.getByRole("dialog", { name: "Share View", exact: true })).not.toBeInTheDocument();
    await expect.element(page.getByRole("alert")).toHaveTextContent(SHARE_ERROR);
    expect(page.getByRole("alert").elements()).toHaveLength(1);
  },
);

it("keeps newer authorization errors visible when Share reopens after a failed action", async () => {
  const shared = savedViewFactory.build({ kind: "shared", name: "Team Orders" });
  await _openPrivate(shared);
  const authError = "The viewer session expired. Reopen the Rowside card in Slack.";
  worker.use(
    http.get(`/api/viewer/shared-views/${shared.id}`, () => HttpResponse.json({ detail: authError }, { status: 401 })),
  );
  await commands.mobileTap(page.getByRole("button", { name: "Controls", exact: true }).selector);
  const trigger = page.getByRole("button", { name: "View Actions", exact: true });
  await _openShare(trigger);
  await commands.mobileTap(page.getByRole("button", { name: "Share", exact: true }).selector);
  await expect
    .element(page.getByRole("dialog", { name: "Share View", exact: true }).getByRole("alert"))
    .toHaveTextContent(SHARE_ERROR);
  await commands.mobileTap(page.getByRole("button", { name: "Cancel", exact: true }).selector);
  await chooseControl(page.getByRole("combobox", { name: "Saved Views", exact: true }), `shared:${shared.id}`);
  await expect.element(page.getByRole("alert")).toHaveTextContent(authError);
  await _openShare(trigger);
  expect(page.getByRole("dialog", { name: "Share View", exact: true }).getByRole("alert").query()).toBeNull();
  await expect.element(page.getByRole("alert")).toHaveTextContent(authError);
  expect(page.getByRole("alert").elements()).toHaveLength(1);

  worker.use(http.get("/api/viewer/state", () => HttpResponse.json({ detail: authError }, { status: 401 })));
  await commands.mobileTap(page.getByRole("button", { name: "Share", exact: true }).selector);
  await expect
    .element(page.getByRole("dialog", { name: "Share View", exact: true }).getByRole("alert"))
    .toHaveTextContent(SHARE_ERROR);
  await expect
    .poll(() =>
      page
        .getByRole("alert")
        .elements()
        .map((element) => element.textContent),
    )
    .toEqual(expect.arrayContaining([SHARE_ERROR, expect.stringContaining(authError)]));
  expect(page.getByRole("alert").elements()).toHaveLength(2);
});

async function _openShare(trigger: ReturnType<typeof page.getByRole>): Promise<void> {
  await commands.mobileTap(trigger.selector);
  await commands.mobileTap(page.getByRole("menuitem", { name: "Share View", exact: true }).selector);
}

async function _openPrivate(extraView?: SavedView) {
  const view = savedViewFactory.build({ name: "Mobile Orders" });
  const result = queryRunResponseFactory.build({ result_id: "6".repeat(32) });
  const shares: ShareViewRequest[] = [];
  const requests: string[] = [];
  const observe = ({ request }: { request: Request }) => {
    if (new URL(request.url).pathname.startsWith("/api/viewer/"))
      requests.push(`${request.method} ${new URL(request.url).pathname}`);
  };
  worker.events.on("request:start", observe);
  onTestFinished(() => worker.events.removeListener("request:start", observe));
  worker.use(
    http.get("/api/viewer/state", () =>
      HttpResponse.json({
        scope: { team_id: "T1", user_id: "U1", file_id: view.definition.source.file_id },
        preferences: { theme: "light", revision: 0 },
        views: [view, ...(extraView ? [extraView] : [])],
        launch: { thread: { channel_id: "C1", thread_ts: "123.456" }, shared_view_id: null },
        initial_view: { source: view.definition.source, view },
      }),
    ),
    http.get("/api/viewer/schema", () => HttpResponse.json({ columns: result.block.columns })),
    http.post("/api/viewer/query/apply", () => HttpResponse.json({ ...result, dataset: null })),
    http.post("/api/viewer/views/share", async ({ request }) => {
      expect(request.headers.get("Authorization")).toBe(`Bearer ${TOKEN}`);
      shares.push((await request.json()) as ShareViewRequest);
      return HttpResponse.json({ detail: SHARE_ERROR }, { status: 503 });
    }),
    ...mswFixtureHandlers(
      baselineRoutes("file", "light", { fileShared: false }).filter((route) => route.path === "/api/viewer/source"),
    ),
  );
  await render(
    <StrictMode>
      <App api={createHostedApi(TOKEN)} />
    </StrictMode>,
  );
  await expect.element(page.getByRole("gridcell", { name: "1", exact: true })).toBeVisible();
  await expect.element(page.getByRole("button", { name: "Run", exact: true })).toBeEnabled();
  return { shares, requests };
}

function _expectTarget(locator: ReturnType<typeof page.getByRole>): void {
  const bounds = locator.element().getBoundingClientRect();
  expect(bounds.width).toBeGreaterThanOrEqual(44);
  expect(bounds.height).toBeGreaterThanOrEqual(44);
}
