import { chooseControl } from "../../test-support/chooseControl";
/**
 * Exercise saved-view menus and file-source contracts through the real App.
 * In-memory responses keep the tests independent of Slack and the backend.
 */
import { afterAll, afterEach, beforeAll, expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { App } from "../App";
import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { createHostedApi } from "../api/hostedApi";
import type { ViewerApi } from "../api/types";
import { queryRunResponseFactory } from "../api/testFactories";
import { savedViewFactory } from "./testFactories";
import type { SavedView, SavedViewDefinition, SaveViewRequest, ShareViewRequest } from "./types";
import "@mantine/core/styles.css";
import "../styles.css";

const worker = setupWorker();

beforeAll(() => worker.start({ quiet: true, onUnhandledRequest: "error" }));
afterEach(() => worker.resetHandlers());
afterAll(() => worker.stop());

it("saves, shares, and reopens tagged file definitions through the hosted API", async () => {
  await page.viewport(1280, 800);
  const result = queryRunResponseFactory.build();
  let privateView: SavedView | undefined;
  let sharedView: SavedView | undefined;
  const save = vi.fn((request: SaveViewRequest) => {
    privateView = savedViewFactory.build({
      name: request.name,
      definition: { ...request.definition, source: { ...request.definition.source, kind: "file" } },
    });
    return privateView;
  });
  const share = vi.fn<(request: ShareViewRequest) => SavedView>(() => {
    sharedView = { ...privateView!, kind: "shared" as const, id: "b".repeat(32) };
    return sharedView;
  });
  const apply = vi.fn<(definition: SavedViewDefinition) => typeof result & { dataset: null }>(() => ({
    ...result,
    dataset: null,
  }));
  worker.use(
    http.get("/api/viewer/source", () =>
      HttpResponse.json({ filename: "orders.parquet", size_bytes: 100, reader: { format: "parquet" } }),
    ),
    http.get("/api/viewer/schema", () => HttpResponse.json({ columns: result.block.columns })),
    http.get("/api/viewer/state", () =>
      HttpResponse.json({
        scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
        preferences: { theme: "light", revision: 0 },
        views: [privateView, sharedView].filter(Boolean),
        launch: { thread: { channel_id: "C1", thread_ts: "123.456" }, shared_view_id: null },
        initial_view: null,
      }),
    ),
    http.post("/api/viewer/query/run", () => HttpResponse.json(result)),
    http.post("/api/viewer/views", async ({ request }) =>
      HttpResponse.json(save((await request.json()) as SaveViewRequest)),
    ),
    http.post("/api/viewer/views/share", async ({ request }) =>
      HttpResponse.json(share((await request.json()) as ShareViewRequest)),
    ),
    http.get("/api/viewer/shared-views/:id", () =>
      HttpResponse.json({ source: sharedView!.definition.source, view: sharedView }),
    ),
    http.post("/api/viewer/query/apply", async ({ request }) =>
      HttpResponse.json(apply((await request.json()) as SavedViewDefinition)),
    ),
  );
  await render(<App api={createHostedApi("browser-session")} />);
  await page.getByRole("textbox", { name: "View Name", exact: true }).fill("Team Orders");
  await page.getByRole("button", { name: "Save View", exact: true }).click();
  await expect.element(page.getByRole("button", { name: "Update Private View" })).toBeEnabled();
  expect(save).toHaveBeenCalledOnce();
  expect(privateView!.definition.source.kind).toBe("file");
  await page.viewport(600, 800);
  await page.getByRole("button", { name: "Controls", exact: true }).click();
  const drawer = page.getByRole("dialog", { name: "Controls" });
  await expect.element(drawer.getByRole("button", { name: "View Actions" })).toBeVisible();
  await page.viewport(1280, 800);
  await expect.element(drawer).not.toBeInTheDocument();
  await page.getByRole("button", { name: "View Actions" }).click();
  await page.getByRole("menuitem", { name: "Share View" }).click();
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect.element(page.getByRole("button", { name: "View Actions" })).toHaveFocus();
  await page.getByRole("button", { name: "View Actions" }).click();
  await page.getByRole("menuitem", { name: "Share View" }).click();
  await page.getByRole("button", { name: "Share", exact: true }).click();
  await expect.element(page.getByRole("button", { name: "Update Shared View" })).toBeEnabled();
  expect(share).toHaveBeenCalledExactlyOnceWith({
    private_view_id: privateView!.id,
    expected_revision: 1,
    name: "Team Orders",
    operation_id: expect.stringMatching(/^[a-f0-9]{32}$/),
  });
  expect(apply).not.toHaveBeenCalled();
  const selector = page.getByRole("combobox", { name: "Saved Views", exact: true });
  await expect.element(selector).toHaveFocus();
  await chooseControl(selector, "");
  await chooseControl(selector, `shared:${sharedView!.id}`);
  await expect.element(page.getByRole("heading", { name: "Query · Team Orders · Shared" })).toBeVisible();
  expect(apply).toHaveBeenCalledExactlyOnceWith(sharedView!.definition);
});

it.each([1280, 600])("opens saved-view actions and restores Share focus at %s pixels", async (width) => {
  await page.viewport(width, 800);
  const view = savedViewFactory.build();
  const result = queryRunResponseFactory.build();
  const share = vi.fn<NonNullable<NonNullable<ViewerApi["state"]>["shareView"]>>(async () => {
    throw new Error("Could not share this view.");
  });
  const api: ViewerApi = {
    fetchSource: vi.fn(async () => ({ kind: "generated" as const, filename: "orders.parquet" })),
    fetchSchema: vi.fn(async () => ({ columns: result.block.columns })),
    fetchRun: vi.fn(async () => result),
    fetchApply: vi.fn(async () => ({ ...result, dataset: null })),
    fetchRows: vi.fn(async () => result.block),
    fetchJson: vi.fn(),
    fetchExport: vi.fn(),
    fetchValues: vi.fn(),
    state: {
      sessionKey: `browser-actions-${width}`,
      load: vi.fn(async () => ({
        scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
        preferences: { theme: "light" as const, revision: 0 },
        views: [view],
        launch: { thread: { channel_id: "C1", thread_ts: "123.456" }, shared_view_id: null },
        initial_view: { source: view.definition.source, view },
      })),
      saveView: vi.fn(),
      deleteView: vi.fn(),
      savePreferences: vi.fn(),
      shareView: share,
    },
  };
  await render(<App api={api} />);
  if (width < 768) {
    await expect.element(page.getByRole("textbox", { name: "SQL query" })).toBeVisible();
    expect(document.body.textContent).not.toContain("Run a SELECT with Ctrl+Enter.");
    await page.getByRole("button", { name: "Controls", exact: true }).click();
    expect(page.getByRole("button", { name: "Edit Query" }).query()).toBeNull();
  }
  const trigger = page.getByRole("button", { name: "View Actions" });
  await expect.element(page.getByRole("textbox", { name: "View Name", exact: true })).toHaveValue(view.name);
  await expect.element(page.getByRole("button", { name: "Update Private View" })).toBeVisible();
  await trigger.click();
  await expect.element(page.getByRole("menu")).toBeVisible();
  await userEvent.keyboard("{ArrowDown}{Escape}");
  await expect.element(trigger).toHaveAttribute("aria-expanded", "false");
  await expect.element(trigger).toHaveFocus();
  await trigger.click();
  await expect.element(page.getByRole("menuitem", { name: "Delete Private View" })).toBeDisabled();
  await page.getByRole("menuitem", { name: "Share View" }).click();
  const name = page.getByRole("textbox", { name: "Shared View Name" });
  await expect.element(name).toHaveFocus();
  await name.fill("Team Orders");
  await page.getByRole("button", { name: "Share", exact: true }).click();
  await expect.poll(() => share.mock.calls.length).toBe(1);
  await expect
    .element(page.getByRole("dialog", { name: "Share View", exact: true }).getByRole("alert"))
    .toHaveTextContent("Could not share this view.");
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect.element(trigger).toHaveFocus();
  await expect.element(page.getByRole("alert")).toHaveTextContent("Could not share this view.");
  await trigger.click();
  await page.getByRole("menuitem", { name: "Share View" }).click();
  await expect.element(name).toHaveValue("Team Orders");
  await userEvent.keyboard("{Escape}");
  await expect.element(trigger).toHaveFocus();
  for (const target of ["Cancel", "Share", "Close Share View"]) {
    await trigger.click();
    await page.getByRole("menuitem", { name: "Share View" }).click();
    if (target === "Close Share View") await userEvent.tab({ shift: true });
    else {
      await userEvent.tab();
      if (target === "Share") await userEvent.tab();
    }
    await expect.element(page.getByRole("button", { name: target, exact: true })).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    await expect.element(trigger).toHaveFocus();
  }
});
