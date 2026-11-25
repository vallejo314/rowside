// @vitest-environment jsdom
import { EditorView } from "@uiw/react-codemirror";
import { act } from "react";
import { cleanup, render, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { App } from "./App";
import type { ViewerApi } from "./api/types";
import type { SavedView } from "./viewer/types";

vi.mock("./grid/gridSetup", () => ({ viewerTheme: {} }));
vi.mock("./grid/QueryGrid", () => ({ QueryGrid: () => <div>Query result</div> }));

it("resets the real editor after editing and saving a view", async () => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  const createRange = document.createRange.bind(document);
  vi.spyOn(document, "createRange").mockImplementation(() =>
    Object.assign(createRange(), {
      getClientRects: () => [],
      getBoundingClientRect: () => new DOMRect(),
    }),
  );
  const block = {
    columns: [{ name: "amount", data_type: "BIGINT" }],
    rows: [[35]],
    start_row: 0,
    end_of_result: true,
  };
  let records: SavedView[] = [];
  const api: ViewerApi = {
    fetchSource: vi.fn(async () => ({ kind: "generated" as const, filename: "orders.parquet" })),
    fetchSchema: vi.fn(async () => ({ columns: block.columns })),
    fetchRun: vi.fn(async () => ({ result_id: "result", block })),
    fetchRows: vi.fn(),
    fetchJson: vi.fn(),
    fetchValues: vi.fn(),
    fetchExport: vi.fn(),
    fetchApply: vi.fn(),
    state: {
      sessionKey: "real-editor-reset",
      load: vi.fn(async () => ({
        scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
        preferences: { theme: "dark" as const, revision: 0 },
        views: records,
      })),
      saveView: vi.fn(async (request) => {
        const view: SavedView = {
          kind: "private",
          id: "saved",
          name: request.name,
          definition: request.definition,
          revision: 1,
        };
        records = [view];
        return view;
      }),
      deleteView: vi.fn(async (request) => {
        records = records.filter((view) => view.id !== request.view_id);
        return { id: request.view_id };
      }),
      savePreferences: vi.fn(),
    },
  };
  try {
    const { container } = render(<App api={api} />);
    const button = (label: string) =>
      [...container.querySelectorAll("button")].find((item) => item.textContent === label)!;
    await waitFor(() => expect(container.querySelector(".cm-content")).not.toBeNull());
    await waitFor(() => expect(api.fetchRun).toHaveBeenCalledOnce());
    const editor = EditorView.findFromDOM(container.querySelector(".cm-content")!)!;
    const sql = "SELECT * FROM data WHERE amount > 30";
    await act(async () => editor.dispatch({ changes: { from: 0, to: editor.state.doc.length, insert: sql } }));
    await act(async () => {
      editor.contentDOM.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Enter", code: "Enter", ctrlKey: true, bubbles: true, cancelable: true }),
      );
    });
    expect(api.fetchRun).toHaveBeenLastCalledWith({ sql, datasetId: undefined }, expect.any(AbortSignal));
    const name = container.querySelector<HTMLInputElement>('[aria-label="View Name"]')!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(name, "Amount > 30");
      name.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => button("Save View").click());
    await waitFor(() => expect(records[0]?.definition.sql).toBe(sql));
    await waitFor(() => expect(button("View Actions")?.disabled).toBe(false));
    await act(async () => button("View Actions").click());
    expect(button("Delete Private View").disabled).toBe(true);
    await act(async () => button("View Actions").click());
    expect(editor.state.doc.toString()).toBe(sql);
    expect(button("Reset").disabled).toBe(false);
    await act(async () => button("Reset").click());
    // Wait for CodeMirror to apply the controlled draft after typing.
    await waitFor(() => expect(editor.state.doc.toString()).toBe("SELECT * FROM data"), { timeout: 3000 });
    expect(api.fetchRun).toHaveBeenCalledTimes(2);
    await act(async () => button("Run").click());
    expect(api.fetchRun).toHaveBeenLastCalledWith(
      { sql: "SELECT * FROM data", datasetId: undefined },
      expect.any(AbortSignal),
    );
  } finally {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  }
});
