// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { DatabaseCatalog } from "../api/databaseApi";
import { databaseEngine } from "../database/engines";
import { DatabaseCatalogPane } from "./DatabaseCatalogPane";

const postgres = databaseEngine("postgres");
const catalog: DatabaseCatalog = {
  database_name: "rowside_demo",
  columns: [
    { schema_name: "one", table_name: "orders", column_name: "id", data_type: "integer", relation_kind: "table" },
    { schema_name: "one", table_name: "orders", column_name: "amount", data_type: "numeric", relation_kind: "table" },
    { schema_name: "two", table_name: "orders", column_name: "other_id", data_type: "integer", relation_kind: "view" },
    { schema_name: "two", table_name: 'odd"name', column_name: "note", data_type: "text", relation_kind: "table" },
  ],
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

it("shows a database tree with schema and relation counts, then selects a filtered view", async () => {
  const onUseQuery = vi.fn();
  const onRefresh = vi.fn();
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () =>
    root.render(
      <MantineProvider>
        <DatabaseCatalogPane
          sourceLabel="Demo Analytics"
          engine={postgres}
          catalog={catalog}
          error={null}
          onRefresh={onRefresh}
          onUseQuery={onUseQuery}
        />
      </MantineProvider>,
    ),
  );

  expect(node.querySelector('[role="tree"]')).not.toBeNull();
  expect(node.querySelector('[data-kind="source"]')?.textContent).toContain("Demo Analytics");
  expect(node.querySelector('[data-kind="database"]')?.textContent).toContain("rowside_demo");
  expect(node.querySelectorAll('[data-kind="schema"]')).toHaveLength(2);
  expect(node.querySelector('[data-kind="tables"]')?.textContent).toContain("1");
  expect([...node.querySelectorAll('[data-kind="views"]')].some((item) => item.textContent?.includes("1"))).toBe(true);
  expect(node.querySelectorAll('[data-kind="table"]')).toHaveLength(0);
  expect(button(node, "Use Query").disabled).toBe(true);

  await act(async () => (node.querySelector('[data-kind="tables"]') as HTMLElement).click());
  expect(node.querySelectorAll('[data-kind="table"]')).toHaveLength(1);

  await act(async () => button(node, "Collapse All").click());
  expect(node.querySelector('[data-kind="table"]')).toBeNull();
  await act(async () => button(node, "Expand All").click());
  expect(node.querySelectorAll('[data-kind="column"]')).toHaveLength(4);

  const tables = [...node.querySelectorAll<HTMLElement>('[data-kind="table"]')];
  const tableEvent = new MouseEvent("contextmenu", { bubbles: true, cancelable: true, button: 2 });
  await act(async () => tables[0].dispatchEvent(tableEvent));
  expect(tableEvent.defaultPrevented).toBe(true);
  await vi.waitFor(() => expect(document.querySelector('[role="menuitem"]')?.textContent).toBe("Query..."));
  const secondTableEvent = new MouseEvent("contextmenu", { bubbles: true, cancelable: true, button: 2 });
  await act(async () => tables[1].dispatchEvent(secondTableEvent));
  expect(secondTableEvent.defaultPrevented).toBe(true);
  await act(async () => (document.querySelector('[role="menuitem"]') as HTMLElement).click());
  expect(onUseQuery).toHaveBeenCalledWith("two", 'odd"name');

  await act(async () =>
    tables[0].dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true, button: 2 })),
  );
  const outsideEvent = new MouseEvent("contextmenu", { bubbles: true, cancelable: true, button: 2 });
  await act(async () => (node.querySelector('[data-kind="view"]') as HTMLElement).dispatchEvent(outsideEvent));
  expect(outsideEvent.defaultPrevented).toBe(false);
  await vi.waitFor(() => expect(document.querySelector('[role="menuitem"]')).toBeNull());

  const search = node.querySelector('[aria-label="Search Database"]') as HTMLInputElement;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(search, "other_id");
    search.dispatchEvent(new Event("input", { bubbles: true }));
  });
  expect(node.querySelectorAll('[data-kind="schema"]')).toHaveLength(1);
  expect(node.querySelectorAll('[data-kind="view"]')).toHaveLength(1);
  expect(node.querySelectorAll('[data-kind="table"]')).toHaveLength(0);
  expect(onUseQuery).toHaveBeenCalledTimes(1);

  await act(async () => (node.querySelector('[data-kind="view"]') as HTMLElement).click());
  const viewEvent = new MouseEvent("contextmenu", { bubbles: true, cancelable: true, button: 2 });
  await act(async () => (node.querySelector('[data-kind="view"]') as HTMLElement).dispatchEvent(viewEvent));
  expect(viewEvent.defaultPrevented).toBe(false);
  expect(document.querySelector('[role="menuitem"]')).toBeNull();
  const touchStart = new Event("touchstart", { bubbles: true, cancelable: true });
  Object.defineProperty(touchStart, "touches", { value: [{ clientX: 8, clientY: 8 }] });
  Object.defineProperty(touchStart, "changedTouches", { value: [{ clientX: 8, clientY: 8 }] });
  await act(async () => (node.querySelector('[data-kind="view"]') as HTMLElement).dispatchEvent(touchStart));
  await act(async () => new Promise((resolve) => setTimeout(resolve, 600)));
  expect(document.querySelector('[role="menuitem"]')).toBeNull();
  expect(button(node, "Use Query").disabled).toBe(false);
  await act(async () => button(node, "Use Query").click());
  expect(onUseQuery).toHaveBeenLastCalledWith("two", "orders");
  await act(async () => button(node, "Refresh Schema").click());
  expect(onRefresh).toHaveBeenCalledOnce();
  await act(async () => root.unmount());
});

it("offers retry after a catalog error and shows the connected database when no relations are granted", async () => {
  const onRefresh = vi.fn();
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () =>
    root.render(
      <MantineProvider>
        <DatabaseCatalogPane
          sourceLabel="Demo Analytics"
          engine={postgres}
          catalog={null}
          error="Database unavailable"
          onRefresh={onRefresh}
          onUseQuery={vi.fn()}
        />
      </MantineProvider>,
    ),
  );
  expect(node.querySelector('[role="alert"]')?.textContent).toContain("Database unavailable");
  await act(async () => button(node, "Retry Schema").click());
  expect(onRefresh).toHaveBeenCalledOnce();
  await act(async () =>
    root.render(
      <MantineProvider>
        <DatabaseCatalogPane
          sourceLabel="Demo Analytics"
          engine={postgres}
          catalog={{ database_name: "empty_db", columns: [] }}
          error={null}
          onRefresh={onRefresh}
          onUseQuery={vi.fn()}
        />
      </MantineProvider>,
    ),
  );
  expect(node.textContent).toContain("No readable tables or views were found.");
  expect(node.querySelector('[data-kind="database"]')?.textContent).toContain("empty_db");
  await act(async () =>
    root.render(
      <MantineProvider>
        <DatabaseCatalogPane
          sourceLabel="Demo Analytics"
          engine={postgres}
          catalog={{ columns: [] }}
          error={null}
          onRefresh={onRefresh}
          onUseQuery={vi.fn()}
        />
      </MantineProvider>,
    ),
  );
  expect(node.querySelector('[data-kind="database"]')?.textContent).toContain("Connected Database");
  await act(async () => root.unmount());
});

it("selects a relation with Enter from the focused tree item", async () => {
  const onUseQuery = vi.fn();
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () =>
    root.render(
      <MantineProvider>
        <DatabaseCatalogPane
          sourceLabel="Demo Analytics"
          engine={postgres}
          catalog={catalog}
          error={null}
          onRefresh={vi.fn()}
          onUseQuery={onUseQuery}
        />
      </MantineProvider>,
    ),
  );
  await act(async () => button(node, "Expand All").click());
  const item = node.querySelector('[data-kind="table"]')?.closest<HTMLElement>('[role="treeitem"]');
  if (!item) throw new Error("Missing table tree item");
  await act(async () => {
    item.focus();
    item.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", bubbles: true, cancelable: true }));
  });
  expect(button(node, "Use Query").disabled).toBe(false);
  await act(async () => button(node, "Use Query").click());
  expect(onUseQuery).toHaveBeenCalledWith("one", "orders");
  await act(async () => root.unmount());
});

it("disables pane and context-menu query actions while a saved view opens", async () => {
  const onUseQuery = vi.fn();
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);
  await act(async () =>
    root.render(
      <MantineProvider>
        <DatabaseCatalogPane
          sourceLabel="Demo Analytics"
          engine={postgres}
          catalog={catalog}
          error={null}
          queryDisabled
          onRefresh={vi.fn()}
          onUseQuery={onUseQuery}
        />
      </MantineProvider>,
    ),
  );
  await act(async () => button(node, "Expand All").click());
  const table = node.querySelector<HTMLElement>('[data-kind="table"]');
  if (!table) throw new Error("Missing table row");
  await act(async () => table.click());
  expect(button(node, "Use Query").disabled).toBe(true);
  await act(async () => button(node, "Use Query").click());
  await act(async () => table.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true })));
  const menuItem = await vi.waitFor(() => {
    const item = document.querySelector<HTMLButtonElement>('[role="menuitem"]');
    if (!item) throw new Error("Missing query menu item");
    return item;
  });
  expect(menuItem.disabled).toBe(true);
  await act(async () => menuItem.click());
  expect(onUseQuery).not.toHaveBeenCalled();
  await act(async () => root.unmount());
});

function button(node: HTMLElement, label: string): HTMLButtonElement {
  const found = [...node.querySelectorAll("button")].find(
    (item) => item.textContent === label || item.getAttribute("aria-label") === label,
  );
  if (!found) throw new Error(`Missing button: ${label}`);
  return found;
}
