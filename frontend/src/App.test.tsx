// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import type { ViewerApi } from "./api/contracts";
import type { WorkbookCatalog, WorkbookDataset, WorkbookInspection } from "./workbook/contracts";

const selected: WorkbookDataset = {
  dataset_id: "a".repeat(32),
  sheet_name: "Orders",
  rectangle: { top: 4, left: 2, bottom: 6, right: 2 },
  columns: [{ name: "id", data_type: "VARCHAR" }],
  row_count: 2,
  warnings: ["Uses saved formula results."],
};
const catalog: WorkbookCatalog = {
  notice: selected.warnings[0],
  sheets: [
    {
      sheet_id: "1",
      name: "Orders",
      hidden: false,
      tables: [{ name: "OrdersData", rectangle: selected.rectangle, columns: ["id"], header_rows: 1, totals_rows: 0 }],
    },
  ],
};
vi.mock("./grid/gridSetup", () => ({ viewerTheme: {} }));
vi.mock("./workbook/WorkbookGrid", () => ({ WorkbookGrid: () => <div>Worksheet grid</div> }));
vi.mock("@uiw/react-codemirror", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@uiw/react-codemirror")>()),
  default: ({ value, onChange }: { value: string; onChange: (value: string) => void }) => (
    <textarea aria-label="SQL query" value={value} onChange={(event) => onChange(event.target.value)} />
  ),
}));
vi.mock("./grid/QueryGrid", () => ({ QueryGrid: () => <div>Query result grid</div> }));
vi.mock("./json/JsonResultView", () => ({ JsonResultView: () => <div>JSON result</div> }));

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

describe("workbook startup", () => {
  it("waits for selection before schema or SQL and binds both to its ID", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    try {
      expect(api.fetchRun).not.toHaveBeenCalled();
      expect(api.fetchSchema).not.toHaveBeenCalled();
      expect(document.activeElement).toBe(ui.container.querySelector(".workbook-picker h2"));
      await confirmSelection(ui.container);
      expect(api.fetchSchema).toHaveBeenCalledWith(expect.any(AbortSignal), selected.dataset_id);
      expect(api.fetchRun).toHaveBeenCalledWith("SELECT * FROM data", expect.any(AbortSignal), selected.dataset_id);
      expect(ui.container.textContent).toContain("Query result grid");
      expect(document.activeElement).toBe(ui.container.querySelector("#query-heading"));
    } finally {
      act(() => ui.root.unmount());
    }
  });

  it("accepts tall imports without running an unrestricted startup query", async () => {
    const api = fakeApi(tallDataset());
    const ui = await mount(api);
    try {
      await confirmSelection(ui.container);
      expect(api.fetchRun).not.toHaveBeenCalled();
      expect(api.fetchSchema).toHaveBeenCalled();
      expect(ui.container.textContent).toContain("Selection imported.");
      expect(document.activeElement).toBe(ui.container.querySelector("#query-heading"));
      const editor = ui.container.querySelector<HTMLTextAreaElement>('textarea[aria-label="SQL query"]')!;
      const sql = "SELECT * FROM data LIMIT 10";
      await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(editor, sql);
        editor.dispatchEvent(new Event("input", { bubbles: true }));
      });
      await click(ui.container, "Run");
      expect(api.fetchRun).toHaveBeenCalledWith(sql, expect.any(AbortSignal), selected.dataset_id);
      expect(ui.container.textContent).toContain("Query result grid");
    } finally {
      act(() => ui.root.unmount());
    }
  });

  it("focuses the reopened chooser and restores its trigger and existing result after Cancel", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    try {
      await confirmSelection(ui.container);
      const result = ui.container.querySelector(".viewer__result-pane");
      await click(ui.container, "Change Dataset");
      expect(document.activeElement).toBe(ui.container.querySelector(".workbook-picker h2"));
      expect(button(ui.container, "Change Dataset")).toBeUndefined();
      await click(ui.container, "Cancel");
      expect(document.activeElement).toBe(button(ui.container, "Change Dataset"));
      expect(ui.container.querySelector(".viewer__result-pane")).toBe(result);
      expect(result?.hasAttribute("hidden")).toBe(false);
      expect(api.fetchRun).toHaveBeenCalledOnce();
    } finally {
      act(() => ui.root.unmount());
    }
  });

  it("keeps the old dataset and result when a replacement import fails", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    try {
      await confirmSelection(ui.container);
      const result = ui.container.querySelector(".viewer__result-pane");
      vi.mocked(api.workbook!.select).mockRejectedValueOnce(new Error("Formula results are missing at B21"));
      await click(ui.container, "Change Dataset");
      await confirmSelection(ui.container);
      expect(ui.container.textContent).toContain("Formula results are missing at B21");
      expect(ui.container.querySelector(".viewer__result-pane")).toBe(result);
      await click(ui.container, "Cancel");
      expect(document.activeElement).toBe(button(ui.container, "Change Dataset"));
      expect(result?.hasAttribute("hidden")).toBe(false);
      expect(api.fetchRun).toHaveBeenCalledOnce();
    } finally {
      act(() => ui.root.unmount());
    }
  });

  it("focuses the replacement query after switching from a small to a tall dataset", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    try {
      await confirmSelection(ui.container);
      const previousHeading = ui.container.querySelector("#query-heading");
      const tall = tallDataset("c".repeat(32));
      vi.mocked(api.workbook!.inspect).mockResolvedValueOnce(inspectionFor(tall));
      vi.mocked(api.workbook!.select).mockResolvedValueOnce(tall);
      await click(ui.container, "Change Dataset");
      await confirmSelection(ui.container);
      expect(document.activeElement).toBe(ui.container.querySelector("#query-heading"));
      expect(document.activeElement).not.toBe(previousHeading);
      expect(ui.container.querySelector(".viewer__result-pane")).toBeNull();
      expect(ui.container.textContent).toContain("Selection imported.");
      expect(api.fetchRun).toHaveBeenCalledOnce();
      expect(api.fetchSchema).toHaveBeenLastCalledWith(expect.any(AbortSignal), tall.dataset_id);
    } finally {
      act(() => ui.root.unmount());
    }
  });

  it("keeps focus in the chooser when an earlier startup query finishes", async () => {
    const api = fakeApi();
    let finish!: (result: Awaited<ReturnType<ViewerApi["fetchRun"]>>) => void;
    const pending = new Promise<Awaited<ReturnType<ViewerApi["fetchRun"]>>>((resolve) => (finish = resolve));
    const result = await api.fetchRun("SELECT * FROM data");
    vi.mocked(api.fetchRun).mockClear().mockReturnValueOnce(pending);
    const ui = await mount(api);
    try {
      await confirmSelection(ui.container);
      await click(ui.container, "Change Dataset");
      const chooserHeading = ui.container.querySelector(".workbook-picker h2");
      expect(document.activeElement).toBe(chooserHeading);
      await act(async () => finish(result));
      expect(document.activeElement).toBe(chooserHeading);
      await click(ui.container, "Cancel");
      expect(document.activeElement).toBe(button(ui.container, "Change Dataset"));
      expect(ui.container.textContent).toContain("Query result grid");
    } finally {
      act(() => ui.root.unmount());
    }
  });

  it("offers Retry Source once when source details fail before the editor is available", async () => {
    const api = fakeApi();
    vi.mocked(api.fetchSource).mockRejectedValueOnce(new Error("Slack file lookup unavailable"));
    const ui = await mount(api);
    try {
      expect(ui.container.textContent!.match(/Slack file lookup unavailable/g)).toHaveLength(1);
      expect(ui.container.textContent).toContain("Use Retry Source to load the file details.");
      expect(ui.container.querySelector("#query-heading")).toBeNull();
      await click(ui.container, "Retry Source");
      expect(api.fetchSource).toHaveBeenCalledTimes(2);
      expect(ui.container.textContent).not.toContain("Slack file lookup unavailable");
      expect(document.activeElement).toBe(ui.container.querySelector(".workbook-picker h2"));
    } finally {
      act(() => ui.root.unmount());
    }
  });
});

function fakeApi(dataset = selected): ViewerApi {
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
    workbook: {
      catalog: vi.fn(async () => ({
        ...catalog,
        sheets: [{ ...catalog.sheets[0], tables: [{ ...catalog.sheets[0].tables[0], rectangle: dataset.rectangle }] }],
      })),
      preview: vi.fn(async () => ({ rectangle: selected.rectangle, rows: [], merges: [] })),
      inspect: vi.fn(async () => inspectionFor(dataset)),
      select: vi.fn(async () => dataset),
    },
  };
}

async function mount(api: ViewerApi) {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => root.render(<App api={api} />));
  return { root, container };
}

function button(container: HTMLElement, text: string): HTMLButtonElement | undefined {
  return [...container.querySelectorAll("button")].find((candidate) => candidate.textContent === text);
}

async function click(container: HTMLElement, text: string) {
  const target = button(container, text)!;
  expect(target).toBeDefined();
  expect(target.disabled).toBe(false);
  await act(async () => {
    target.focus();
    target.click();
  });
}

async function confirmSelection(container: HTMLElement) {
  await click(container, "Preview Selection");
  await click(container, "Use Selection");
}

function tallDataset(datasetId = selected.dataset_id): WorkbookDataset {
  return {
    ...selected,
    dataset_id: datasetId,
    row_count: 100_005,
    rectangle: { ...selected.rectangle, bottom: selected.rectangle.top + 100_005 },
  };
}

function inspectionFor(dataset: WorkbookDataset): WorkbookInspection {
  return {
    sheet_name: dataset.sheet_name,
    rectangle: dataset.rectangle,
    columns: dataset.columns,
    row_count: dataset.row_count,
    warnings: dataset.warnings,
  };
}
