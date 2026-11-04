/**
 * Exercise saved-view menus and nested Share/Controls focus through the real App.
 * An in-memory API fake keeps the browser test independent of Slack and the backend.
 */
import { expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { App } from "../App";
import type { ViewerApi } from "../api/contracts";
import { queryRunResponseFactory } from "../api/testFactories";
import { savedViewFactory } from "./testFactories";
import "@mantine/core/styles.css";
import "../styles.css";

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
  if (width < 768) await page.getByRole("button", { name: "Controls", exact: true }).click();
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
