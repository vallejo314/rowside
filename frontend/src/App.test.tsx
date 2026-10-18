// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import type { ViewerApi } from "./api/contracts";
import type { WorkbookDataset } from "./workbook/contracts";

const selected: WorkbookDataset = {
  dataset_id: "a".repeat(32),
  sheet_name: "Orders",
  rectangle: { top: 4, left: 2, bottom: 6, right: 4 },
  columns: [{ name: "id", data_type: "VARCHAR" }],
  row_count: 2,
  warnings: ["Uses saved formula results."],
};
const picker = vi.hoisted(() => ({ dataset: null as WorkbookDataset | null }));
vi.mock("./grid/gridSetup", () => ({ viewerTheme: {} }));
vi.mock("./workbook/WorkbookPicker", () => ({
  WorkbookPicker: ({ onSelect }: { onSelect: (dataset: WorkbookDataset) => void }) => (
    <button onClick={() => onSelect(picker.dataset!)}>Confirm workbook selection</button>
  ),
}));
vi.mock("./sql/SqlEditor", async () => {
  const { useEffect } = await import("react");
  return {
    SqlEditor: ({ fetchSchema }: { fetchSchema: () => Promise<unknown> }) => {
      useEffect(() => {
        void fetchSchema();
      }, [fetchSchema]);
      return <div>SQL editor</div>;
    },
  };
});
vi.mock("./grid/QueryGrid", () => ({ QueryGrid: () => <div>Query result grid</div> }));
vi.mock("./json/JsonResultView", () => ({ JsonResultView: () => <div>JSON result</div> }));

afterEach(() => vi.unstubAllGlobals());

describe("workbook startup", () => {
  it("waits for selection before schema or SQL and binds both to its ID", async () => {
    picker.dataset = selected;
    const api = fakeApi();
    const ui = await mount(api);
    try {
      expect(api.fetchRun).not.toHaveBeenCalled();
      expect(api.fetchSchema).not.toHaveBeenCalled();
      await act(async () => ui.container.querySelector<HTMLButtonElement>("button")!.click());
      expect(api.fetchSchema).toHaveBeenCalledWith(undefined, selected.dataset_id);
      expect(api.fetchRun).toHaveBeenCalledWith("SELECT * FROM data", expect.any(AbortSignal), selected.dataset_id);
      expect(ui.container.textContent).toContain("Query result grid");
    } finally {
      act(() => ui.root.unmount());
    }
  });

  it("accepts tall imports without running an unrestricted startup query", async () => {
    picker.dataset = { ...selected, row_count: 100_005 };
    const api = fakeApi();
    const ui = await mount(api);
    try {
      await act(async () => ui.container.querySelector<HTMLButtonElement>("button")!.click());
      expect(api.fetchRun).not.toHaveBeenCalled();
      expect(api.fetchSchema).toHaveBeenCalled();
      expect(ui.container.textContent).toContain("Selection imported.");
    } finally {
      act(() => ui.root.unmount());
    }
  });
});

function fakeApi(): ViewerApi {
  return {
    fetchSource: vi.fn(async () => ({
      kind: "viewer_file" as const,
      filename: "orders.xlsx",
      size_bytes: 100,
      reader: { format: "xlsx" as const },
    })),
    fetchSchema: vi.fn(async () => ({ columns: selected.columns })),
    fetchRun: vi.fn(async () => ({
      result_id: "b".repeat(32),
      block: { columns: selected.columns, rows: [["001"]], start_row: 0, end_of_result: true },
    })),
    fetchRows: vi.fn(),
    fetchJson: vi.fn(),
    fetchExport: vi.fn(),
    fetchValues: vi.fn(),
    workbook: { catalog: vi.fn(), preview: vi.fn(), inspect: vi.fn(), select: vi.fn() },
  };
}

async function mount(api: ViewerApi) {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const container = document.createElement("div");
  const root = createRoot(container);
  await act(async () => root.render(<App api={api} />));
  return { root, container };
}
