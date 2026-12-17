// @vitest-environment jsdom
import { act, StrictMode } from "react";
import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, waitFor, within } from "@testing-library/react";
import _ from "lodash";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WorkbookPicker } from "./WorkbookPicker";
import type { WorkbookApi, WorkbookCatalog } from "./types";
import { workbookDatasetFactory } from "./testFactories";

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
const dataset = workbookDatasetFactory.build({
  rectangle: { top: 4, left: 2, bottom: 6, right: 4 },
  warnings: [catalog.notice],
});

beforeEach(() => {
  HTMLElement.prototype.scrollIntoView = vi.fn();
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
  cleanup();
  vi.unstubAllGlobals();
});

describe("workbook selection confirmation", () => {
  it.each(["catalog", "preview"] as const)("reports a synchronous %s failure and permits retry", async (method) => {
    const api = fakeApi();
    vi.mocked(api[method]).mockImplementationOnce(() => {
      throw new Error(`${method} unavailable`);
    });
    const ui = await mount(api);
    expect((await ui.findByRole("alert")).textContent).toContain(`${method} unavailable`);
    await act(async () => button(ui.container, method === "catalog" ? "Retry Workbook" : "Retry Preview").click());
    await waitFor(() => expect(ui.queryByRole("alert")).toBeNull());
    expect(api[method]).toHaveBeenCalledTimes(2);
  });

  it("skips queued catalog reads retired by StrictMode cleanup", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    ui.unmount();
    vi.mocked(api.catalog).mockClear();
    const strict = render(
      <StrictMode>
        <MantineProvider>
          <WorkbookPicker api={api} />
        </MantineProvider>
      </StrictMode>,
    );
    await waitFor(() => expect(strict.queryByText("Reading workbook…")).toBeNull());
    expect(api.catalog).toHaveBeenCalledOnce();
  });

  it.each(["inspect", "select"] as const)("admits one %s before the busy render", async (method) => {
    const api = fakeApi();
    const selected = vi.fn();
    const ui = await mount(api, selected);
    if (method === "select") await act(async () => button(ui.container, "Preview Selection").click());
    const reply = deferred<Awaited<ReturnType<WorkbookApi["select"]>>>();
    vi.mocked(api[method]).mockReturnValue(reply.promise);
    const target = button(ui.container, method === "inspect" ? "Preview Selection" : "Use Selection");
    act(() => {
      target.click();
      target.click();
    });
    expect(api[method]).toHaveBeenCalledOnce();
    await act(async () => reply.resolve(dataset));
    expect(selected).toHaveBeenCalledTimes(method === "select" ? 1 : 0);
  });

  it("starts a fresh session after returning to a previously used API", async () => {
    const api = fakeApi();
    const replacement = fakeApi();
    const oldInspection = deferred<Awaited<ReturnType<WorkbookApi["inspect"]>>>();
    const newInspection = deferred<Awaited<ReturnType<WorkbookApi["inspect"]>>>();
    const newCatalog = deferred<WorkbookCatalog>();
    vi.mocked(api.inspect).mockReturnValueOnce(oldInspection.promise).mockReturnValueOnce(newInspection.promise);
    vi.mocked(replacement.catalog).mockReturnValue(new Promise(() => {}));
    const ui = await mount(api);
    fireEvent.click(ui.getByLabelText("Show Hidden Worksheets"));
    fireEvent.change(ui.getByLabelText("Jump to Cell"), { target: { value: "Z99" } });
    fireEvent.click(button(ui.container, "Preview Selection"));
    const signal = vi.mocked(api.inspect).mock.lastCall![1]!;
    ui.rerender(
      <MantineProvider>
        <WorkbookPicker api={replacement} />
      </MantineProvider>,
    );
    vi.mocked(api.catalog).mockReturnValueOnce(newCatalog.promise);
    ui.rerender(
      <MantineProvider>
        <WorkbookPicker api={api} />
      </MantineProvider>,
    );
    expect(signal.aborted).toBe(true);
    expect(ui.queryByText("Reading workbook…")).not.toBeNull();
    await act(async () => newCatalog.resolve(catalog));
    expect((ui.getByLabelText("Show Hidden Worksheets") as HTMLInputElement).checked).toBe(false);
    expect((ui.getByLabelText("Jump to Cell") as HTMLInputElement).value).toBe("A1");
    expect(button(ui.container, "Preview Selection").disabled).toBe(false);
    fireEvent.click(button(ui.container, "Preview Selection"));
    await act(async () => oldInspection.resolve(dataset));
    expect(button(ui.container, "Inspecting Selection…").disabled).toBe(true);
    expect(ui.queryByRole("region", { name: "Selection column names and types" })).toBeNull();
    await act(async () => newInspection.resolve(dataset));
    expect(button(ui.container, "Use Selection").disabled).toBe(false);
  });

  it("keeps the current preview when Go targets its existing origin", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    await waitFor(() => expect(api.preview).toHaveBeenCalledOnce());
    fireEvent.change(ui.getByLabelText("Jump to Cell"), { target: { value: "$B$4" } });
    fireEvent.click(button(ui.container, "Go"));
    await act(async () => {});
    expect(api.preview).toHaveBeenCalledOnce();
    expect(ui.container.textContent).toContain("Showing B4:U53");
  });

  it("ignores a cancelled import while another inspection is pending", async () => {
    const api = fakeApi();
    const selected = vi.fn();
    const cancel = vi.fn();
    const imported = deferred<Awaited<ReturnType<WorkbookApi["select"]>>>();
    const inspected = deferred<Awaited<ReturnType<WorkbookApi["inspect"]>>>();
    const ui = await mount(api, selected, cancel);
    await act(async () => button(ui.container, "Preview Selection").click());
    vi.mocked(api.select).mockReturnValue(imported.promise);
    fireEvent.click(button(ui.container, "Use Selection"));
    const signal = vi.mocked(api.select).mock.lastCall![1]!;
    fireEvent.click(button(ui.container, "Cancel"));
    expect(signal.aborted).toBe(true);
    expect(cancel).toHaveBeenCalledOnce();
    vi.mocked(api.inspect).mockReturnValue(inspected.promise);
    fireEvent.click(button(ui.container, "Preview Selection"));
    await act(async () => imported.resolve(dataset));
    expect(selected).not.toHaveBeenCalled();
    expect(button(ui.container, "Inspecting Selection…").disabled).toBe(true);
    await act(async () => inspected.resolve(dataset));
    expect(button(ui.container, "Use Selection").disabled).toBe(false);
  });

  it("shows native Table headers and resets selection on a hidden worksheet", async () => {
    const api = fakeApi();
    const table = { ...catalog.sheets[0].tables[0], header_rows: 0, totals_rows: 1 };
    vi.mocked(api.catalog).mockResolvedValue({
      ...catalog,
      sheets: [{ ...catalog.sheets[0], tables: [table] }, catalog.sheets[1]],
    });
    const ui = await mount(api);
    const headers = ui.getByLabelText("First selected row contains headers") as HTMLInputElement;
    expect(headers.checked).toBe(false);
    expect(headers.disabled).toBe(true);
    await act(async () => button(ui.container, "Preview Selection").click());
    expect(api.inspect).toHaveBeenLastCalledWith(
      { sheet_id: "1", table_name: "OrdersData", has_headers: true },
      expect.any(AbortSignal),
    );
    fireEvent.click(ui.getByLabelText("Show Hidden Worksheets"));
    expect(button(ui.container, "Use Selection").disabled).toBe(false);
    chooseOption(ui.container, ui.getByRole("combobox", { name: "Worksheet" }), "2");
    expect(ui.queryByRole("region", { name: "Selection column names and types" })).toBeNull();
    expect(button(ui.container, "Use Selection").disabled).toBe(true);
    expect((ui.getByLabelText("Cell Range") as HTMLInputElement).value).toBe("A1:D20");
    fireEvent.click(ui.getByLabelText("Show Hidden Worksheets"));
    expect((ui.getByRole("combobox", { name: "Worksheet" }) as HTMLInputElement).value).toContain("Hidden");
    await act(async () => button(ui.container, "Preview Selection").click());
    expect(api.inspect).toHaveBeenLastCalledWith(
      { sheet_id: "2", rectangle: { top: 1, left: 1, bottom: 20, right: 4 }, has_headers: true },
      expect.any(AbortSignal),
    );
    expect(api.select).not.toHaveBeenCalled();
  });

  it("requires a fresh inspection after changing a Table to a typed range", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    await act(async () => button(ui.container, "Preview Selection").click());
    chooseOption(ui.container, ui.getByRole("combobox", { name: "Table or Range" }), "");
    expect(button(ui.container, "Use Selection").disabled).toBe(true);
    fireEvent.change(ui.getByLabelText("Cell Range"), { target: { value: "B4:A1" } });
    expect(button(ui.container, "Preview Selection").disabled).toBe(true);
    expect(ui.getByRole("alert").textContent).toContain("Enter a valid rectangle");
    fireEvent.change(ui.getByLabelText("Cell Range"), { target: { value: " $b$14:$d$17 " } });
    await act(async () => button(ui.container, "Preview Selection").click());
    expect(api.inspect).toHaveBeenLastCalledWith(
      { sheet_id: "1", rectangle: { top: 14, left: 2, bottom: 17, right: 4 }, has_headers: true },
      expect.any(AbortSignal),
    );
    expect(button(ui.container, "Use Selection").disabled).toBe(false);
    expect(api.select).not.toHaveBeenCalled();
  });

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
      ui.unmount();
    }
  });

  it("uses drag coordinates and invalidates inspection when header interpretation changes", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    try {
      const selectCells = await ui.findByRole("button", { name: "Drag source cells" });
      await act(async () => selectCells.click());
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
      ui.unmount();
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
      ui.unmount();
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
      ui.unmount();
    }
  });

  it("keeps confirmation disabled after an inspection error and allows retry", async () => {
    const api = fakeApi();
    vi.mocked(api.inspect).mockRejectedValueOnce(new Error("Could not inspect the selected cells"));
    const ui = await mount(api);
    try {
      await act(async () => button(ui.container, "Preview Selection").click());
      expect(ui.getByRole("alert").textContent).toContain("Could not inspect the selected cells");
      expect(button(ui.container, "Use Selection").disabled).toBe(true);
      await act(async () => button(ui.container, "Preview Selection").click());
      expect(ui.queryByRole("alert")).toBeNull();
      expect(button(ui.container, "Use Selection").disabled).toBe(false);
      expect(api.select).not.toHaveBeenCalled();
    } finally {
      ui.unmount();
    }
  });

  it("hides a late preview after moving to a different window", async () => {
    const api = fakeApi();
    let finishOld!: (value: Awaited<ReturnType<WorkbookApi["preview"]>>) => void;
    let finishNew!: (value: Awaited<ReturnType<WorkbookApi["preview"]>>) => void;
    vi.mocked(api.preview)
      .mockReturnValueOnce(new Promise((resolve) => (finishOld = resolve)))
      .mockReturnValueOnce(new Promise((resolve) => (finishNew = resolve)));
    const ui = await mount(api);
    try {
      await waitFor(() => expect(api.preview).toHaveBeenCalledOnce());
      const oldSignal = vi.mocked(api.preview).mock.calls[0][1]!;
      fireEvent.click(button(ui.container, "Next Rows"));
      await waitFor(() => expect(api.preview).toHaveBeenCalledTimes(2));
      expect(oldSignal.aborted).toBe(true);
      await act(async () => finishOld({ rectangle: dataset.rectangle, rows: [], merges: [] }));
      expect(ui.container.textContent).toContain("Loading cells…");
      await act(async () =>
        finishNew({ rectangle: { top: 54, left: 2, bottom: 103, right: 21 }, rows: [], merges: [] }),
      );
      expect(ui.container.textContent).toContain("Showing B54:U103");
    } finally {
      ui.unmount();
    }
  });

  it("does not retry a failed preview while an import is pending", async () => {
    const api = fakeApi();
    vi.mocked(api.preview).mockRejectedValueOnce(new Error("Preview unavailable"));
    let finish!: (value: Awaited<ReturnType<WorkbookApi["select"]>>) => void;
    vi.mocked(api.select).mockReturnValueOnce(new Promise((resolve) => (finish = resolve)));
    const ui = await mount(api);
    try {
      await waitFor(() => expect(ui.getByRole("button", { name: "Retry Preview" })).toBeDefined());
      await act(async () => button(ui.container, "Preview Selection").click());
      await act(async () => button(ui.container, "Use Selection").click());
      expect(button(ui.container, "Retry Preview").disabled).toBe(true);
      expect(api.preview).toHaveBeenCalledOnce();
      await act(async () => finish(dataset));
    } finally {
      ui.unmount();
    }
  });

  it("aborts an inspection when its workbook API changes", async () => {
    const api = fakeApi();
    const replacement = fakeApi();
    let finish!: (value: Awaited<ReturnType<WorkbookApi["inspect"]>>) => void;
    vi.mocked(api.inspect).mockReturnValueOnce(new Promise((resolve) => (finish = resolve)));
    const ui = await mount(api);
    try {
      fireEvent.click(button(ui.container, "Preview Selection"));
      const signal = vi.mocked(api.inspect).mock.lastCall![1]!;
      ui.rerender(
        <MantineProvider>
          <WorkbookPicker api={replacement} />
        </MantineProvider>,
      );
      expect(signal.aborted).toBe(true);
      await act(async () => finish(_.omit(dataset, "dataset_id")));
      await waitFor(() => expect(replacement.catalog).toHaveBeenCalledOnce());
      expect(ui.queryByRole("region", { name: "Selection column names and types" })).toBeNull();
      expect(button(ui.container, "Use Selection").disabled).toBe(true);
    } finally {
      ui.unmount();
    }
  });

  it("ignores a catalog response from the previous workbook API", async () => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: false,
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    const api = fakeApi();
    const replacement = fakeApi();
    let finish!: (value: WorkbookCatalog) => void;
    vi.mocked(api.catalog).mockReturnValueOnce(new Promise((resolve) => (finish = resolve)));
    const ui = render(
      <MantineProvider>
        <WorkbookPicker api={api} />
      </MantineProvider>,
    );
    try {
      await waitFor(() => expect(api.catalog).toHaveBeenCalledOnce());
      const signal = vi.mocked(api.catalog).mock.lastCall![0]!;
      ui.rerender(
        <MantineProvider>
          <WorkbookPicker api={replacement} />
        </MantineProvider>,
      );
      expect(signal.aborted).toBe(true);
      await act(async () => finish({ notice: "Old workbook", sheets: [] }));
      await waitFor(() => expect(ui.getByRole("combobox", { name: "Worksheet" })).toBeDefined());
      expect(ui.container.textContent).toContain(catalog.notice);
      expect(ui.container.textContent).not.toContain("Old workbook");
    } finally {
      ui.unmount();
    }
  });

  it("shows the worksheet placeholder when no visible sheet is initially selected", async () => {
    const api = fakeApi();
    vi.mocked(api.catalog).mockResolvedValue({
      notice: catalog.notice,
      sheets: [{ sheet_id: "2", name: "Hidden", hidden: true, tables: [] }],
    });
    const ui = await mount(api);
    const worksheet = ui.getByRole("combobox", { name: "Worksheet" }) as HTMLInputElement;
    expect(worksheet.value).toBe("");
    expect(worksheet.placeholder).toBe("Choose a Worksheet");
    expect(button(ui.container, "Preview Selection").disabled).toBe(true);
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
  const ui = render(
    <MantineProvider>
      <WorkbookPicker api={api} onSelect={onSelect} onCancel={onCancel} />
    </MantineProvider>,
  );
  await waitFor(() => expect(ui.queryByText("Reading workbook…")).toBeNull());
  return ui;
}

function chooseOption(container: HTMLElement, control: HTMLElement, value: string): void {
  fireEvent.click(control);
  const listboxId = control.getAttribute("aria-controls");
  const listbox = listboxId ? container.querySelector<HTMLElement>(`[id="${listboxId}"]`) : null;
  const option = (listbox ?? container).querySelector(`[role="option"][value="${value}"]`);
  if (!option) throw new Error(`Missing option: ${value}`);
  fireEvent.click(option);
}

function button(container: HTMLElement, text: string): HTMLButtonElement {
  return within(container).getByRole("button", { name: text }) as HTMLButtonElement;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((complete) => {
    resolve = complete;
  });
  return { promise, resolve };
}
