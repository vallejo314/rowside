// @vitest-environment jsdom
import { act } from "react";
import { MantineProvider } from "@mantine/core";
import _ from "lodash";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { WorkbookPicker } from "./WorkbookPicker";
import type { WorkbookApi, WorkbookCatalog, WorkbookDataset } from "./contracts";

vi.mock("./WorkbookGrid", () => ({
  WorkbookGrid: ({
    onSelect,
  }: {
    onSelect: (range: { top: number; left: number; bottom: number; right: number }) => void;
  }) => <button onClick={() => onSelect({ top: 14, left: 2, bottom: 17, right: 4 })}>Drag source cells</button>,
}));

const catalog: WorkbookCatalog = {
  notice: "Uses saved formula results.",
  sheets: [
    {
      sheet_id: "1",
      name: "Orders",
      hidden: false,
      tables: [
        {
          name: "OrdersData",
          rectangle: { top: 4, left: 2, bottom: 6, right: 4 },
          columns: ["id", "amount", "active"],
          header_rows: 1,
          totals_rows: 0,
        },
      ],
    },
    { sheet_id: "2", name: "Hidden", hidden: true, tables: [] },
  ],
};
const dataset: WorkbookDataset = {
  dataset_id: "a".repeat(32),
  sheet_name: "Orders",
  rectangle: { top: 4, left: 2, bottom: 6, right: 4 },
  columns: [{ name: "id", data_type: "VARCHAR" }],
  row_count: 2,
  warnings: [catalog.notice],
};

afterEach(() => vi.unstubAllGlobals());

describe("workbook selection confirmation", () => {
  it("requires full inspection, then commits the named Table explicitly", async () => {
    const api = fakeApi();
    const selected = vi.fn();
    const ui = await mount(api, selected);
    try {
      expect(ui.container.textContent).toContain(catalog.notice);
      expect(button(ui.container, "Use Selection").disabled).toBe(true);
      expect(api.inspect).not.toHaveBeenCalled();
      await act(async () => button(ui.container, "Preview Selection").click());
      expect(api.inspect).toHaveBeenCalledWith(
        { sheet_id: "1", table_name: "OrdersData", has_headers: true },
        expect.any(AbortSignal),
      );
      expect(ui.container.textContent).toContain("VARCHAR");
      await act(async () => button(ui.container, "Use Selection").click());
      expect(selected).toHaveBeenCalledWith(dataset, { sheet_id: "1", table_name: "OrdersData", has_headers: true });
    } finally {
      act(() => ui.root.unmount());
    }
  });

  it("uses drag coordinates and invalidates inspection when header interpretation changes", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    try {
      await act(async () => button(ui.container, "Drag source cells").click());
      const input = ui.container.querySelector<HTMLInputElement>('input[placeholder="B4:G212"]')!;
      expect(input.value).toBe("B14:D17");
      await act(async () => button(ui.container, "Preview Selection").click());
      expect(api.inspect).toHaveBeenLastCalledWith(
        { sheet_id: "1", rectangle: { top: 14, left: 2, bottom: 17, right: 4 }, has_headers: true },
        expect.any(AbortSignal),
      );
      const headers = ui.container.querySelector<HTMLInputElement>('input[type="checkbox"]')!;
      await act(async () => headers.click());
      expect(button(ui.container, "Use Selection").disabled).toBe(true);
      expect(api.select).not.toHaveBeenCalled();
    } finally {
      act(() => ui.root.unmount());
    }
  });

  it("allows Cancel after catalog failure without changing the old selection", async () => {
    const api = fakeApi();
    vi.mocked(api.catalog).mockRejectedValue(new Error("Workbook is temporarily unavailable"));
    const cancel = vi.fn();
    const selected = vi.fn();
    const ui = await mount(api, selected, cancel);
    try {
      expect(ui.container.textContent).toContain("temporarily unavailable");
      await act(async () => button(ui.container, "Cancel").click());
      expect(cancel).toHaveBeenCalledOnce();
      expect(selected).not.toHaveBeenCalled();
    } finally {
      act(() => ui.root.unmount());
    }
  });

  it("keeps selection errors visible and does not publish a failed import", async () => {
    const api = fakeApi();
    vi.mocked(api.select).mockRejectedValue(new Error("Formula results are missing at B21"));
    const selected = vi.fn();
    const ui = await mount(api, selected);
    try {
      await act(async () => button(ui.container, "Preview Selection").click());
      await act(async () => button(ui.container, "Use Selection").click());
      expect(ui.container.textContent).toContain("missing at B21");
      expect(selected).not.toHaveBeenCalled();
    } finally {
      act(() => ui.root.unmount());
    }
  });
});

function fakeApi(): WorkbookApi {
  const inspection = _.omit(dataset, "dataset_id");
  return {
    catalog: vi.fn(async () => catalog),
    preview: vi.fn(async (request) => ({
      rectangle: { top: request.top, left: request.left, bottom: request.top + 49, right: request.left + 19 },
      rows: [],
      merges: [],
    })),
    inspect: vi.fn(async () => inspection),
    select: vi.fn(async () => dataset),
  };
}

async function mount(api: WorkbookApi, onSelect = vi.fn(), onCancel?: () => void) {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  const container = document.createElement("div");
  const root = createRoot(container);
  await act(async () =>
    root.render(
      <MantineProvider>
        <WorkbookPicker api={api} onSelect={onSelect} onCancel={onCancel} />
      </MantineProvider>,
    ),
  );
  return { root, container };
}

function button(container: HTMLElement, text: string): HTMLButtonElement {
  return [...container.querySelectorAll("button")].find((candidate) => candidate.textContent === text)!;
}
