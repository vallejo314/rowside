// @vitest-environment jsdom
import { act, StrictMode } from "react";
import { cleanup, render, waitFor, within, type RenderResult } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import type { ViewerApi } from "./api/types";
import { queryRunResponseFactory } from "./api/testFactories";
import type { WorkbookCatalog, WorkbookDataset, WorkbookInspection } from "./workbook/types";
import { workbookDatasetFactory } from "./workbook/testFactories";
import type { SavedView, StoredViewerState, ViewerRecovery, ViewerStateApi } from "./viewer/types";
import { draftStorageKeys } from "./viewer/draftKeys";
import { savedViewFactory } from "./viewer/testFactories";
import { COMPACT_QUERY } from "./viewer/compactReader";
import type { EditorView, ReactCodeMirrorProps, ViewUpdate } from "@uiw/react-codemirror";
const captured = vi.hoisted(() => ({ viewer: null as import("./viewer/ViewerController").ViewerController | null }));
vi.mock("./viewer/ViewerController", async (importOriginal) => {
  const original = await importOriginal<typeof import("./viewer/ViewerController")>();
  return {
    ...original,
    ViewerController: class extends original.ViewerController {
      constructor(api: ViewerApi) {
        super(api);
        captured.viewer = this;
      }
    },
  };
});

const selected = workbookDatasetFactory.build({
  dataset_id: "a".repeat(32),
  rectangle: { top: 4, left: 2, bottom: 6, right: 2 },
  warnings: ["Uses saved formula results."],
});
const workbookCard: StoredViewerState = {
  scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
  preferences: { theme: "dark", revision: 0 },
  views: [],
  launch: { thread: null, message: { channel_id: "C1", message_ts: "123.456" }, shared_view_id: null },
};
beforeEach(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  HTMLElement.prototype.scrollIntoView = vi.fn();
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
});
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
vi.mock("@uiw/react-codemirror", async (importOriginal) => {
  const original = await importOriginal<typeof import("@uiw/react-codemirror")>();
  return {
    ...original,
    default: ({ value = "", extensions = [] }: ReactCodeMirrorProps) => {
      const state = original.EditorState.create({ doc: value, extensions });
      return (
        <textarea
          aria-label="SQL query"
          value={value}
          onChange={(event) => {
            const transaction = state.update({
              changes: { from: 0, to: state.doc.length, insert: event.target.value },
            });
            const view = { state: transaction.state } as EditorView;
            const update: ViewUpdate = {
              view,
              state: transaction.state,
              transactions: [transaction],
              changes: transaction.changes,
              startState: state,
              docChanged: transaction.docChanged,
              viewportChanged: false,
              viewportMoved: false,
              heightChanged: false,
              geometryChanged: transaction.docChanged,
              focusChanged: false,
              selectionSet: transaction.selection !== undefined,
            };
            for (const listener of transaction.state.facet(original.EditorView.updateListener)) listener(update);
          }}
        />
      );
    },
  };
});
vi.mock("./grid/QueryGrid", () => ({
  QueryGrid: ({ resultId }: { resultId: string }) => <div data-result-id={resultId}>Query result grid</div>,
}));
vi.mock("./json/JsonResultView", () => ({ JsonResultView: () => <div>JSON result</div> }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("workbook startup", () => {
  it("keeps a newer workbook selection and draft ahead of a delayed automatic query", async () => {
    const now = Date.now();
    let time = now;
    const clock = vi.spyOn(Date, "now").mockImplementation(() => time);
    const expires_at = Math.floor(now / 1000) + 600;
    const recovery = (digit: string) => ({ reference: digit.repeat(64), expires_at });
    const key = (grant: ViewerRecovery) => draftStorageKeys(workbookCard, grant.reference).key;
    const old = recovery("a");
    const slow = recovery("b");
    const newer = recovery("c");
    const last = recovery("d");
    const updated_at = now - 5_000;
    const oldSelection = { sheet_id: "1", table_name: "OldTable", has_headers: true };
    const newSelection = { sheet_id: "1", table_name: "NewTable", has_headers: true };
    const sql = "SELECT id FROM data";
    localStorage.setItem(
      key(old),
      JSON.stringify({
        sql,
        executed_sql: sql,
        workbook_selection: oldSelection,
        result_settings: { grid: { sorts: [], filters: {} }, columns: [] },
        result_view: "table",
        expires_at,
        updated_at,
      }),
    );
    try {
      const api = fakeApi();
      api.state = fakeStateApi({ sessionKey: "slow-workbook-lease", load: async () => workbookCard });
      const result = await api.fetchRun({ sql });
      let finishRun!: (value: typeof result) => void;
      vi.mocked(api.fetchRun)
        .mockClear()
        .mockReturnValueOnce(
          new Promise((resolve) => {
            finishRun = resolve;
          }),
        );
      const slowUi = await mount(api, false, slow);
      expect(api.fetchRun).toHaveBeenCalledOnce();

      const peer = fakeApi(tallDataset());
      peer.state = fakeStateApi({ sessionKey: "newer-workbook-lease", load: async () => workbookCard });
      const peerUi = await mount(peer, false, newer);
      time += 1_000;
      await act(async () => captured.viewer!.importDataset(newSelection));
      const draft = "SELECT new_id FROM data WHERE";
      await editSql(peerUi.container, draft);

      time += 1_000;
      await act(async () => finishRun(result));
      const replayed = JSON.parse(localStorage.getItem(key(slow))!);
      expect(replayed.result_settings.columns).not.toHaveLength(0);
      expect(replayed.updated_at).toBe(updated_at);
      slowUi.unmount();

      const reopened = fakeApi();
      reopened.state = fakeStateApi({ sessionKey: "final-workbook-lease", load: async () => workbookCard });
      const final = await mount(reopened, false, last);
      expect(reopened.workbook!.select).toHaveBeenCalledExactlyOnceWith(newSelection, expect.any(AbortSignal));
      expect(within(final.container).getByRole("textbox", { name: "SQL query" })).toHaveProperty("value", draft);
    } finally {
      cleanup();
      clock.mockRestore();
      for (const grant of [old, slow, newer, last]) localStorage.removeItem(key(grant));
    }
  });

  it("restores the draft and runs the last successful SQL with the fresh dataset ID", async () => {
    const first = fakeApi();
    first.state = fakeStateApi({ sessionKey: "first-workbook-grant", load: async () => workbookCard });
    const recovery = { reference: "1".repeat(64), expires_at: Math.floor(Date.now() / 1000) + 600 };
    const nextRecovery = { ...recovery, reference: "2".repeat(64) };
    const firstKey = draftStorageKeys(workbookCard, recovery.reference).key;
    const nextKey = draftStorageKeys(workbookCard, nextRecovery.reference).key;
    const ui = await mount(first, true, recovery);
    try {
      await confirmSelection(ui.container);
      const executedSql = "SELECT id FROM data LIMIT 5";
      const draft = "SELECT id FROM data WHERE";
      await editSql(ui.container, executedSql);
      await click(ui.container, "Run");
      await editSql(ui.container, draft);
      const [selection] = vi.mocked(first.workbook!.select).mock.lastCall!;
      const checkpoint = JSON.parse(localStorage.getItem(firstKey)!);
      expect(checkpoint).toMatchObject({ sql: draft, executed_sql: executedSql, workbook_selection: selection });
      expect(localStorage.getItem(firstKey)).not.toContain(selected.dataset_id);
      ui.unmount();

      const freshDataset = { ...selected, dataset_id: "f".repeat(32) };
      const next = fakeApi(freshDataset);
      next.state = fakeStateApi({ sessionKey: "next-workbook-grant", load: async () => workbookCard });
      let finishImport!: (dataset: WorkbookDataset) => void;
      vi.mocked(next.workbook!.select).mockReturnValueOnce(
        new Promise((resolve) => {
          finishImport = resolve;
        }),
      );
      const reopened = await mount(next, true, nextRecovery);
      expect(next.workbook!.select).toHaveBeenCalledExactlyOnceWith(selection, expect.any(AbortSignal));
      expect(reopened.container.querySelector(".workbook-picker")).toBeNull();
      expect(next.workbook!.catalog).not.toHaveBeenCalled();
      expect(next.fetchRun).not.toHaveBeenCalled();
      await act(async () => finishImport(freshDataset));
      expect(next.fetchRun).toHaveBeenCalledExactlyOnceWith(
        { sql: executedSql, datasetId: freshDataset.dataset_id, state: { sorts: [], filters: {} } },
        expect.any(AbortSignal),
      );
      expect(reopened.getByRole("textbox", { name: "SQL query" })).toHaveProperty("value", draft);
      expect(JSON.parse(localStorage.getItem(nextKey)!)).toMatchObject({
        sql: draft,
        executed_sql: executedSql,
        workbook_selection: selection,
        updated_at: checkpoint.updated_at,
      });
    } finally {
      localStorage.removeItem(firstKey);
      localStorage.removeItem(nextKey);
    }
  });

  it.each([null, "SELECT * FROM data", "SELECT id FROM data LIMIT 5"])(
    "recovers a tall range with executed SQL %s",
    async (executedSql) => {
      const api = fakeApi(tallDataset());
      api.state = fakeStateApi({ sessionKey: "tall-range-grant", load: async () => workbookCard });
      const recovery = { reference: "3".repeat(64), expires_at: Math.floor(Date.now() / 1000) + 600 };
      const key = draftStorageKeys(workbookCard, recovery.reference).key;
      const selection = { sheet_id: "1", rectangle: tallDataset().rectangle, has_headers: false };
      const draft = executedSql ? "" : "SELECT id FROM data WHERE";
      localStorage.setItem(
        key,
        JSON.stringify({
          sql: draft,
          executed_sql: executedSql,
          result_view: "table",
          expires_at: recovery.expires_at,
          workbook_selection: selection,
        }),
      );
      try {
        const ui = await mount(api, false, recovery);
        expect(api.workbook!.select).toHaveBeenCalledExactlyOnceWith(selection, expect.any(AbortSignal));
        if (executedSql && executedSql !== "SELECT * FROM data") {
          expect(api.fetchRun).toHaveBeenCalledExactlyOnceWith(
            { sql: executedSql, datasetId: selected.dataset_id },
            expect.any(AbortSignal),
          );
        } else {
          expect(api.fetchRun).not.toHaveBeenCalled();
          expect(ui.container.textContent).toContain("Selection imported.");
        }
        expect(ui.container.querySelector(".workbook-picker")).toBeNull();
        expect(ui.getByRole("textbox", { name: "SQL query" })).toHaveProperty("value", draft);
      } finally {
        localStorage.removeItem(key);
      }
    },
  );

  it("replaces the saved draft and result state when a different range is imported", async () => {
    const api = fakeApi(tallDataset());
    api.state = fakeStateApi({ sessionKey: "workbook-replace-after-recovery", load: async () => workbookCard });
    const recovery = { reference: "9".repeat(64), expires_at: Math.floor(Date.now() / 1000) + 600 };
    const key = draftStorageKeys(workbookCard, recovery.reference).key;
    const selection = { sheet_id: "1", table_name: "OrdersData", has_headers: true };
    localStorage.setItem(
      key,
      JSON.stringify({
        sql: "SELECT id FROM data WHERE",
        executed_sql: "SELECT id FROM data LIMIT 5",
        result_view: "json",
        json_position: { row: 12, offset: 0.2 },
        workbook_selection: selection,
        expires_at: recovery.expires_at,
      }),
    );
    try {
      const ui = await mount(api, false, recovery);
      expect(api.fetchRun).toHaveBeenCalledOnce();
      const nextRange = { sheet_id: "1", rectangle: tallDataset().rectangle, has_headers: false };
      await act(async () => captured.viewer!.importDataset(nextRange));
      expect(ui.getByRole("textbox", { name: "SQL query" })).toHaveProperty("value", "SELECT * FROM data");
      expect(api.fetchRun).toHaveBeenCalledOnce();
      expect(JSON.parse(localStorage.getItem(key)!)).toMatchObject({
        sql: "SELECT * FROM data",
        executed_sql: null,
        result_view: "table",
        position: null,
        json_position: null,
        result_settings: null,
        workbook_selection: nextRange,
      });
    } finally {
      localStorage.removeItem(key);
    }
  });

  it("keeps the imported dataset and draft when the last query fails to reopen", async () => {
    const api = fakeApi();
    api.state = fakeStateApi({ sessionKey: "workbook-query-retry", load: async () => workbookCard });
    vi.mocked(api.fetchRun).mockRejectedValueOnce(new Error("Column not found"));
    const recovery = { reference: "8".repeat(64), expires_at: Math.floor(Date.now() / 1000) + 600 };
    const key = draftStorageKeys(workbookCard, recovery.reference).key;
    const draft = "SELECT id FROM data LIMIT 1";
    localStorage.setItem(
      key,
      JSON.stringify({
        sql: draft,
        executed_sql: "SELECT old_id FROM data",
        result_view: "table",
        expires_at: recovery.expires_at,
        workbook_selection: { sheet_id: "1", table_name: "OrdersData", has_headers: true },
      }),
    );
    try {
      const ui = await mount(api, false, recovery);
      expect(ui.container.querySelector(".workbook-picker")).toBeNull();
      expect(ui.container.textContent).toContain("Column not found Run the query to retry.");
      expect(ui.getByRole("textbox", { name: "SQL query" })).toHaveProperty("value", draft);
      expect(api.fetchRun).toHaveBeenCalledOnce();
      expect(JSON.parse(localStorage.getItem(key)!).executed_sql).toBe("SELECT old_id FROM data");
      await click(ui.container, "Run");
      expect(api.fetchRun).toHaveBeenLastCalledWith(
        { sql: draft, datasetId: selected.dataset_id },
        expect.any(AbortSignal),
      );
      expect(ui.container.textContent).not.toContain("Column not found");
      expect(JSON.parse(localStorage.getItem(key)!).executed_sql).toBe(draft);
    } finally {
      localStorage.removeItem(key);
    }
  });

  it("offers the workbook picker when the saved selection can no longer be imported", async () => {
    const api = fakeApi();
    api.state = fakeStateApi({ sessionKey: "stale-workbook-grant", load: async () => workbookCard });
    vi.mocked(api.workbook!.select).mockRejectedValueOnce(new Error("Table not found"));
    const recovery = { reference: "4".repeat(64), expires_at: Math.floor(Date.now() / 1000) + 600 };
    const key = draftStorageKeys(workbookCard, recovery.reference).key;
    const selection = { sheet_id: "1", table_name: "OldTable", has_headers: true };
    localStorage.setItem(
      key,
      JSON.stringify({ sql: "", expires_at: recovery.expires_at, workbook_selection: selection }),
    );
    try {
      const ui = await mount(api, false, recovery);
      await waitFor(() => expect(ui.container.querySelector(".workbook-picker")).not.toBeNull());
      expect(ui.container.textContent).toContain("Could not reopen the previous workbook selection.");
      expect(api.fetchRun).not.toHaveBeenCalled();
      await confirmSelection(ui.container);
      expect(ui.container.textContent).not.toContain("Could not reopen the previous workbook selection.");
      expect(JSON.parse(localStorage.getItem(key)!).workbook_selection.table_name).toBe("OrdersData");
    } finally {
      localStorage.removeItem(key);
    }
  });

  it("waits for a saved workbook view to restore without showing the workbook chooser", async () => {
    const api = fakeApi();
    const view: SavedView = {
      kind: "shared",
      id: "a".repeat(32),
      name: "Saved Workbook",
      revision: 1,
      definition: {
        version: 1,
        source: { file_id: "F1", workbook: { sheet_id: "1", table_name: "OrdersData", has_headers: true } },
        sql: "SELECT id FROM data",
        grid: { sorts: [], filters: {} },
        columns: [],
        result_view: "table",
      },
    };
    const identity: StoredViewerState = {
      ...workbookCard,
      launch: { ...workbookCard.launch!, shared_view_id: view.id },
      views: [view],
      initial_view: { source: view.definition.source, view },
    };
    api.state = fakeStateApi({
      sessionKey: "saved-workbook-startup",
      load: vi.fn(async () => identity),
    });
    const recovery = { reference: "5".repeat(64), expires_at: Math.floor(Date.now() / 1000) + 600 };
    const key = draftStorageKeys(identity, recovery.reference).key;
    localStorage.setItem(
      key,
      JSON.stringify({
        sql: "",
        expires_at: recovery.expires_at,
        workbook_selection: { sheet_id: "1", table_name: "DifferentTable", has_headers: true },
      }),
    );
    let finishApply!: (response: Awaited<ReturnType<ViewerApi["fetchApply"]>>) => void;
    vi.mocked(api.fetchApply).mockReturnValueOnce(new Promise((resolve) => (finishApply = resolve)));
    const ui = await mount(api, false, recovery);
    try {
      await flushMetadata();
      expect(api.fetchApply).toHaveBeenCalledWith(view.definition, expect.any(AbortSignal));
      expect(ui.container.querySelector(".workbook-picker")).toBeNull();
      expect(ui.container.textContent).toContain("Opening saved view…");
      expect(api.workbook!.catalog).not.toHaveBeenCalled();

      await act(async () =>
        finishApply({
          result_id: "d".repeat(32),
          block: { columns: selected.columns, rows: [["001"]], start_row: 0, end_of_result: true },
          dataset: selected,
        }),
      );
      expect(ui.container.querySelector(".workbook-picker")).toBeNull();
      expect(ui.container.querySelector("#query-heading")?.textContent).toBe("Query · Saved Workbook · Shared");
      expect(ui.container.querySelector(".viewer__result-pane")).not.toBeNull();
      expect(api.workbook!.select).not.toHaveBeenCalled();
    } finally {
      ui.unmount();
      localStorage.removeItem(key);
    }
  });

  it.each(["another card", "an expired grant", "an invalid selection"])(
    "requires a fresh import for a workbook checkpoint from %s",
    async (caseName) => {
      const api = fakeApi();
      api.state = fakeStateApi({ sessionKey: `ignored-workbook-${caseName}`, load: async () => workbookCard });
      const now = Math.floor(Date.now() / 1000);
      const recovery = { reference: "6".repeat(64), expires_at: now + 600 };
      const old = { ...recovery, reference: "7".repeat(64) };
      const identity =
        caseName === "another card"
          ? {
              ...workbookCard,
              launch: { ...workbookCard.launch!, message: { channel_id: "C1", message_ts: "123.457" } },
            }
          : workbookCard;
      const key = draftStorageKeys(identity, old.reference).key;
      localStorage.setItem(
        key,
        JSON.stringify({
          sql: "",
          expires_at: caseName === "an expired grant" ? now - 1 : old.expires_at,
          workbook_selection: {
            sheet_id: caseName === "an invalid selection" ? "invalid" : "1",
            table_name: "OrdersData",
            has_headers: true,
          },
        }),
      );
      try {
        const ui = await mount(api, false, recovery);
        await waitFor(() => expect(ui.container.querySelector(".workbook-picker")).not.toBeNull());
        expect(api.workbook!.select).not.toHaveBeenCalled();
        expect(api.fetchRun).not.toHaveBeenCalled();
      } finally {
        localStorage.removeItem(key);
      }
    },
  );

  it("waits for selection before schema or SQL and binds both to its ID", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    try {
      expect(api.fetchRun).not.toHaveBeenCalled();
      expect(api.fetchSchema).not.toHaveBeenCalled();
      expect(document.activeElement).toBe(ui.container.querySelector(".workbook-picker h2"));
      await confirmSelection(ui.container);
      expect(api.fetchSchema).toHaveBeenCalledWith({ datasetId: selected.dataset_id }, expect.any(AbortSignal));
      expect(api.fetchRun).toHaveBeenCalledWith(
        { sql: "SELECT * FROM data", datasetId: selected.dataset_id },
        expect.any(AbortSignal),
      );
      expect(ui.container.textContent).toContain("Query result grid");
      expect(document.activeElement).toBe(ui.container.querySelector("#query-heading"));
    } finally {
      ui.unmount();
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
      expect(api.fetchRun).toHaveBeenCalledWith({ sql, datasetId: selected.dataset_id }, expect.any(AbortSignal));
      expect(ui.container.textContent).toContain("Query result grid");
    } finally {
      ui.unmount();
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
      ui.unmount();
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
      ui.unmount();
    }
  });

  it("cancels a pending replacement import without publishing its late response", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    try {
      await confirmSelection(ui.container);
      const result = ui.container.querySelector(".viewer__result-pane");
      const oldDataset = captured.viewer!.getSnapshot().dataset;
      let finish!: (dataset: WorkbookDataset) => void;
      vi.mocked(api.workbook!.select).mockReturnValueOnce(new Promise((resolve) => (finish = resolve)));
      await click(ui.container, "Change Dataset");
      await click(ui.container, "Preview Selection");
      await click(ui.container, "Use Selection");
      const requestSignal = vi.mocked(api.workbook!.select).mock.lastCall![1]!;
      await click(ui.container, "Cancel");
      expect(requestSignal.aborted).toBe(true);
      expect(document.activeElement).toBe(button(ui.container, "Change Dataset"));
      await act(async () => finish({ ...selected, dataset_id: "late-dataset" }));
      expect(captured.viewer!.getSnapshot().dataset).toEqual(oldDataset);
      expect(ui.container.querySelector(".viewer__result-pane")).toBe(result);
      expect(result?.hasAttribute("hidden")).toBe(false);
    } finally {
      ui.unmount();
    }
  });

  it("focuses the replacement query after switching from a small to a tall dataset", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    try {
      await confirmSelection(ui.container);
      const previousHeading = ui.container.querySelector("#query-heading");
      await editSql(ui.container, "SELECT id FROM data");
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
      expect(api.fetchSchema).toHaveBeenLastCalledWith({ datasetId: tall.dataset_id }, expect.any(AbortSignal));
      expect(ui.container.querySelector<HTMLTextAreaElement>('textarea[aria-label="SQL query"]')?.value).toBe(
        "SELECT * FROM data",
      );
    } finally {
      ui.unmount();
    }
  });

  it("keeps focus in the chooser when an earlier startup query finishes", async () => {
    const api = fakeApi();
    let finish!: (result: Awaited<ReturnType<ViewerApi["fetchRun"]>>) => void;
    const pending = new Promise<Awaited<ReturnType<ViewerApi["fetchRun"]>>>((resolve) => (finish = resolve));
    const result = await api.fetchRun({ sql: "SELECT * FROM data" });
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
      ui.unmount();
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
      ui.unmount();
    }
  });
});

describe("SQL draft and result lifecycle", () => {
  it("shows a file query below compact Controls without another action", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query.includes("max-width: 48rem"),
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    const api = fakeApi();
    vi.mocked(api.fetchSource).mockResolvedValueOnce({ kind: "generated", filename: "orders.parquet" });
    const ui = await mount(api);
    try {
      await flushMetadata();
      const query = ui.container.querySelector<HTMLElement>(".viewer__sql-slot")!;
      expect(query.hidden).toBe(false);
      expect(query.querySelector('[aria-label="SQL query"]')).not.toBeNull();
      await click(ui.container, "Controls");
      expect(button(document.body, "Edit Query")).toBeUndefined();
      expect(query.hidden).toBe(false);
      expect(api.fetchRun).toHaveBeenCalledOnce();
    } finally {
      ui.unmount();
    }
  });

  it("keeps the query visible and mounted while mobile controls open and close", async () => {
    const viewportListeners = new Set<(event: MediaQueryListEvent) => void>();
    const viewport = {
      matches: true,
      media: COMPACT_QUERY,
      addEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) =>
        viewportListeners.add(listener),
      removeEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) =>
        viewportListeners.delete(listener),
    };
    vi.stubGlobal("matchMedia", (query: string) =>
      query === viewport.media
        ? viewport
        : { matches: false, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() },
    );
    const api = fakeApi();
    const ui = await mount(api);
    try {
      await confirmSelection(ui.container);
      await act(async () => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())));
      expect(document.activeElement).toBe(button(ui.container, "Controls"));
      const editor = ui.container.querySelector<HTMLTextAreaElement>('[aria-label="SQL query"]')!;
      const result = ui.container.querySelector(".viewer__result-pane");
      const sqlSlot = ui.container.querySelector<HTMLElement>(".viewer__sql-slot")!;
      expect(sqlSlot.hidden).toBe(false);
      await click(ui.container, "Controls");
      expect(button(document.body, "Edit Query")).toBeUndefined();
      expect(button(document.body, "Hide Query")).toBeUndefined();
      await act(async () =>
        document.activeElement?.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })),
      );
      expect(sqlSlot.hidden).toBe(false);
      expect(ui.container.querySelector('[aria-label="SQL query"]')).toBe(editor);
      expect(button(ui.container, "Controls")?.getAttribute("aria-expanded")).toBe("false");
      expect(ui.container.querySelector(".viewer__result-pane")).toBe(result);
      await act(async () => {
        viewport.matches = false;
        viewportListeners.forEach((listener) => listener({ matches: false } as MediaQueryListEvent));
      });
      expect(sqlSlot.hidden).toBe(false);
      expect(ui.container.querySelector('[aria-label="SQL query"]')).toBe(editor);
      expect(ui.container.querySelector(".viewer__result-pane")).toBe(result);
      await act(async () => {
        viewport.matches = true;
        viewportListeners.forEach((listener) => listener({ matches: true } as MediaQueryListEvent));
      });
      expect(sqlSlot.hidden).toBe(false);
      expect(ui.container.querySelector(".viewer__result-pane")).toBe(result);
      expect(api.fetchRun).toHaveBeenCalledOnce();
    } finally {
      ui.unmount();
    }
  });

  it("opens and focuses the query after a large workbook import on a narrow screen", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query.includes("max-width"),
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    const api = fakeApi(tallDataset());
    const ui = await mount(api);
    try {
      await confirmSelection(ui.container);
      await act(async () => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())));
      expect(ui.container.querySelector<HTMLElement>(".viewer__sql-slot")?.hidden).toBe(false);
      expect(document.activeElement).toBe(ui.container.querySelector("#query-heading"));
      expect(api.fetchRun).not.toHaveBeenCalled();
    } finally {
      ui.unmount();
    }
  });

  it("shows Save errors and Export results inside narrow Controls", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query.includes("max-width"),
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    const api = fakeApi();
    api.state = fakeStateApi({
      sessionKey: "compact-feedback",
      load: vi.fn(async () => ({
        scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
        preferences: { theme: "dark" as const, revision: 0 },
        views: [],
      })),
      saveView: vi.fn(async () => {
        throw new Error("Save unavailable");
      }),
    });
    vi.mocked(api.fetchExport)
      .mockRejectedValueOnce(new Error("Export unavailable"))
      .mockResolvedValueOnce({ download_path: "/api/export/ready", expires_in_seconds: 60 });
    const ui = await mount(api);
    try {
      await flushMetadata();
      await confirmSelection(ui.container);
      await click(ui.container, "Controls");
      const drawer = await within(document.body).findByRole("dialog", { name: "Controls" });
      const name = drawer.querySelector<HTMLInputElement>('[aria-label="View Name"]')!;
      await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(name, "Orders");
        name.dispatchEvent(new Event("input", { bubbles: true }));
      });
      await click(drawer, "Save View");
      expect(drawer.textContent).toContain("Save unavailable");
      expect(ui.container.textContent).not.toContain("Save unavailable");

      const exportSelect = drawer.querySelector<HTMLInputElement>('input[aria-label="Export Query Result"]')!;
      await _chooseControlOption(exportSelect, "csv");
      expect(drawer.textContent).toContain("Export unavailable");
      expect(ui.container.textContent).not.toContain("Export unavailable");
      await _chooseControlOption(exportSelect, "csv");
      expect(drawer.querySelector<HTMLInputElement>('[aria-label="CSV download link"]')?.value).toContain(
        "/api/export/ready",
      );
      expect(button(drawer, "Copy Link")).toBeDefined();
      expect(ui.container.querySelector('[aria-label="CSV download link"]')).toBeNull();
      await act(async () =>
        document.activeElement?.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })),
      );
      expect(ui.container.querySelector<HTMLInputElement>('[aria-label="CSV download link"]')?.value).toContain(
        "/api/export/ready",
      );
    } finally {
      ui.unmount();
    }
  });

  it("keeps a newer draft when Run finishes and preserves the result after a failed replacement", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    try {
      await confirmSelection(ui.container);
      const submittedSql = "SELECT id FROM data LIMIT 1";
      const newerDraft = "SELECT count(*) FROM data";
      const completed = {
        result_id: "c".repeat(32),
        block: { columns: selected.columns, rows: [["002"]], start_row: 0, end_of_result: true },
      };
      let finish!: (result: typeof completed) => void;
      vi.mocked(api.fetchRun).mockReturnValueOnce(new Promise((resolve) => (finish = resolve)));

      await editSql(ui.container, submittedSql);
      await click(ui.container, "Run");
      expect(api.fetchRun).toHaveBeenLastCalledWith(
        { sql: submittedSql, datasetId: selected.dataset_id },
        expect.any(AbortSignal),
      );
      await editSql(ui.container, newerDraft);
      await act(async () => finish(completed));

      const editor = ui.container.querySelector<HTMLTextAreaElement>('textarea[aria-label="SQL query"]')!;
      expect(editor.value).toBe(newerDraft);
      expect(ui.container.querySelector("[data-result-id]")?.getAttribute("data-result-id")).toBe(completed.result_id);
      const result = ui.container.querySelector(".viewer__result-pane");

      vi.mocked(api.fetchRun).mockRejectedValueOnce(new Error("Invalid SQL"));
      await click(ui.container, "Run");
      expect(api.fetchRun).toHaveBeenLastCalledWith(
        { sql: newerDraft, datasetId: selected.dataset_id },
        expect.any(AbortSignal),
      );
      expect(ui.container.textContent).toContain("Invalid SQL");
      expect(ui.container.querySelector(".viewer__result-pane")).toBe(result);
      expect(editor.value).toBe(newerDraft);

      await click(ui.container, "Reset");
      expect(editor.value).toBe("SELECT * FROM data");
      expect(ui.container.textContent).not.toContain("Invalid SQL");
      expect(ui.container.querySelector(".viewer__result-pane")).toBe(result);
      expect(api.fetchRun).toHaveBeenCalledTimes(3);
    } finally {
      ui.unmount();
    }
  });

  it("ignores a late startup response after a manually submitted query succeeds", async () => {
    const api = fakeApi();
    const startupResult = await api.fetchRun({ sql: "SELECT * FROM data" });
    let finish!: (result: typeof startupResult) => void;
    vi.mocked(api.fetchRun)
      .mockClear()
      .mockReturnValueOnce(new Promise((resolve) => (finish = resolve)));
    const ui = await mount(api);
    try {
      await confirmSelection(ui.container);
      const startupSignal = vi.mocked(api.fetchRun).mock.calls[0][1]!;
      const manualResult = { ...startupResult, result_id: "c".repeat(32) };
      vi.mocked(api.fetchRun).mockResolvedValueOnce(manualResult);
      await editSql(ui.container, "SELECT id FROM data LIMIT 1");
      await click(ui.container, "Run");
      expect(startupSignal.aborted).toBe(true);
      await act(async () => finish(startupResult));

      expect(ui.container.querySelector("[data-result-id]")?.getAttribute("data-result-id")).toBe(
        manualResult.result_id,
      );
      expect(ui.container.querySelector<HTMLTextAreaElement>('textarea[aria-label="SQL query"]')?.value).toBe(
        "SELECT id FROM data LIMIT 1",
      );
      expect(api.fetchRun).toHaveBeenCalledTimes(2);
    } finally {
      ui.unmount();
    }
  });
});

describe("private saved views", () => {
  it("keeps a Share name after closing narrow Controls and switching to wide layout", async () => {
    const listeners = new Set<(event: MediaQueryListEvent) => void>();
    const viewport = {
      matches: true,
      media: COMPACT_QUERY,
      addEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) => listeners.add(listener),
      removeEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) =>
        listeners.delete(listener),
    };
    vi.stubGlobal("matchMedia", (query: string) =>
      query === viewport.media
        ? viewport
        : { matches: false, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() },
    );
    const api = fakeApi();
    vi.mocked(api.fetchSource).mockResolvedValue({ kind: "generated", filename: "orders.parquet" });
    const view = savedViewFactory.build({ definition: { sql: "SELECT * FROM data" } });
    vi.mocked(api.fetchApply).mockResolvedValue({
      result_id: "d".repeat(32),
      block: { columns: selected.columns, rows: [["001"]], start_row: 0, end_of_result: true },
      dataset: null,
    });
    api.state = fakeStateApi({
      sessionKey: "compact-share-name",
      load: vi.fn(async () => ({
        scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
        preferences: { theme: "dark" as const, revision: 0 },
        views: [view],
        launch: { thread: { channel_id: "C1", thread_ts: "123.456" }, shared_view_id: null },
      })),
      shareView: vi.fn(),
    });
    const ui = await mount(api);
    try {
      await flushMetadata();
      await click(ui.container, "Controls");
      const drawer = await within(document.body).findByRole("dialog", { name: "Controls" });
      const views = drawer.querySelector<HTMLInputElement>('input[aria-label="Saved Views"]')!;
      await _chooseControlOption(views, `private:${view.id}`);
      await click(drawer, "View Actions");
      await click(drawer, "Share View");
      const name = document.querySelector<HTMLInputElement>('input[aria-label="Shared View Name"]')!;
      await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(name, "Team Orders");
        name.dispatchEvent(new Event("input", { bubbles: true }));
      });
      await click(document.body, "Cancel");
      await act(async () =>
        document.activeElement?.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })),
      );
      await waitFor(() => expect(document.querySelector('[role="dialog"]')).toBeNull());

      await click(ui.container, "Controls");
      const reopened = await within(document.body).findByRole("dialog", { name: "Controls" });
      await click(reopened, "View Actions");
      await click(document.body, "Share View");
      expect(document.querySelector<HTMLInputElement>('input[aria-label="Shared View Name"]')?.value).toBe(
        "Team Orders",
      );
      await click(document.body, "Cancel");
      await act(async () => {
        viewport.matches = false;
        listeners.forEach((listener) => listener({ matches: false } as MediaQueryListEvent));
      });
      await waitFor(() => expect(reopened.isConnected).toBe(false));
      await click(ui.container, "View Actions");
      await click(ui.container, "Share View");
      expect(document.querySelector<HTMLInputElement>('input[aria-label="Shared View Name"]')?.value).toBe(
        "Team Orders",
      );
      expect(api.state.shareView).not.toHaveBeenCalled();
    } finally {
      ui.unmount();
    }
  });

  it.each([false, true])("shares, updates, copies, and deletes views (focus moved=%s)", async (focusMoved) => {
    const api = fakeApi();
    vi.mocked(api.fetchSource).mockResolvedValue({ kind: "generated", filename: "orders.parquet" });
    const original = savedViewFactory.build();
    let records = [original];
    let finishShare!: () => void;
    const shareReady = new Promise<void>((resolve) => {
      finishShare = resolve;
    });
    api.state = fakeStateApi({
      sessionKey: "shared-actions",
      load: vi.fn(async () => ({
        scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
        preferences: { theme: "dark" as const, revision: 0 },
        views: records,
        launch: { thread: { channel_id: "C1", thread_ts: "123.456" }, shared_view_id: null },
      })),
      deleteView: vi.fn(async (request) => {
        records = records.filter((view) => view.id !== request.view_id);
        return { id: request.view_id };
      }),
      getShared: vi.fn(async (id) => ({
        source: original.definition.source,
        view: records.find((view) => view.id === id)!,
      })),
      shareView: vi.fn(async (request) => {
        await shareReady;
        const view: SavedView = { ...original, kind: "shared", id: "b".repeat(32), name: request.name };
        records = [...records, view];
        return view;
      }),
      updateShared: vi.fn(async (request) => {
        const view: SavedView = {
          kind: "shared",
          id: request.view_id,
          revision: request.expected_revision + 1,
          name: request.name,
          definition: request.definition,
        };
        records = records.map((item) => (item.id === view.id ? view : item));
        return view;
      }),
      copyToPrivate: vi.fn(async () => {
        const shared = records.find((view) => view.kind === "shared")!;
        const copied: SavedView = { ...shared, kind: "private", id: original.id, revision: 2 };
        records = records.map((item) => (item.id === original.id ? copied : item));
        return copied;
      }),
    });
    const ui = await mount(api);
    try {
      await flushMetadata();
      const dropdown = ui.container.querySelector<HTMLInputElement>('input[aria-label="Saved Views"]')!;
      await act(async () => dropdown.click());
      expect(
        [...ui.container.querySelectorAll('[role="option"]')].map((option) => option.getAttribute("value")),
      ).toContain(`private:${original.id}`);
      await _chooseControlOption(dropdown, `private:${original.id}`);
      await click(ui.container, "View Actions");
      expect(ui.container.textContent).toContain("Share View");
      await click(ui.container, "Share View");
      await act(async () => {
        document
          .querySelector("[role=dialog] form")!
          .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      });
      const otherControl = ui.container.querySelector<HTMLInputElement>('[aria-label="Theme"]')!;
      if (focusMoved) await act(async () => otherControl.focus());
      await act(async () => finishShare());
      await flushMetadata();
      expect(api.state.shareView).toHaveBeenCalledWith({
        private_view_id: original.id,
        expected_revision: 1,
        name: "Orders",
        operation_id: expect.stringMatching(/^[a-f0-9]{32}$/),
      });
      expect(dropdown.value).toBe("Orders");
      expect(document.activeElement).toBe(focusMoved ? otherControl : dropdown);
      expect(button(ui.container, "Update Shared View")).toBeDefined();
      expect(ui.container.querySelector("#query-heading")?.textContent).toBe("Query · Orders · Shared");
      await act(async () => dropdown.click());
      expect(
        within(within(ui.container).getByRole("group", { name: "Private Views", hidden: true })).getAllByRole(
          "option",
          { hidden: true },
        ),
      ).toHaveLength(1);
      expect(
        within(within(ui.container).getByRole("group", { name: "Shared Views", hidden: true })).getAllByRole("option", {
          hidden: true,
        }),
      ).toHaveLength(1);
      await act(async () => dropdown.click());
      await click(ui.container, "Update Shared View");
      await flushMetadata();
      expect(api.state.updateShared).toHaveBeenCalledWith(
        expect.objectContaining({ view_id: "b".repeat(32), expected_revision: 1 }),
      );
      expect(api.state.saveView).not.toHaveBeenCalled();
      await editSql(ui.container, "SELECT count(*) FROM data");
      const result = ui.container.querySelector(".viewer__result-pane");
      await click(ui.container, "View Actions");
      await click(ui.container, "Copy to Private");
      await flushMetadata();
      expect(api.state.copyToPrivate).toHaveBeenCalledWith({ shared_view_id: "b".repeat(32), expected_revision: 2 });
      expect(dropdown.value).toBe("Orders");
      expect(document.activeElement).toBe(dropdown);
      expect(button(ui.container, "Update Private View")).toBeDefined();
      expect(ui.container.querySelector<HTMLTextAreaElement>('[aria-label="SQL query"]')?.value).toBe(
        "SELECT count(*) FROM data",
      );
      expect(ui.container.querySelector(".viewer__result-pane")).toBe(result);
      expect(records).toHaveLength(2);
      await click(ui.container, "View Actions");
      expect(button(ui.container, "Delete Private View")?.disabled).toBe(true);
      expect(ui.container.querySelector(".viewer__result-pane")).toBe(result);
      expect(records).toHaveLength(2);
      expect(api.state.deleteView).not.toHaveBeenCalled();
    } finally {
      ui.unmount();
    }
  });

  it.each([
    [false, false],
    [true, false],
    [false, true],
    [true, true],
  ])(
    "opens the shared launch or deleted fallback before default startup (deleted=%s, retry=%s)",
    async (deleted, retry) => {
      const api = fakeApi();
      vi.mocked(api.fetchSource).mockResolvedValue({ kind: "generated", filename: "orders.parquet" });
      const view = savedViewFactory.build({
        kind: "shared",
        name: "Shared Orders",
        revision: 3,
        definition: { sql: "SELECT id FROM data LIMIT 1" },
      });
      api.state = fakeStateApi({
        sessionKey: `initial-shared-${deleted}`,
        load: vi.fn(async () => ({
          scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
          preferences: { theme: "dark" as const, revision: 0 },
          views: deleted ? [] : [view],
          launch: { thread: null, shared_view_id: view.id },
          initial_view: { source: view.definition.source, view: deleted ? null : view },
        })),
      });
      let metadataAvailable = !retry;
      if (retry) {
        const load = vi.mocked(api.state.load).getMockImplementation()!;
        vi.mocked(api.state.load).mockImplementation(async (signal) => {
          if (!metadataAvailable) throw new Error("Temporary metadata outage");
          return load(signal);
        });
      }
      const ui = await mount(api, true);
      try {
        await flushMetadata();
        if (retry) {
          expect(ui.container.textContent).toContain("Temporary metadata outage");
          expect(ui.container.textContent).not.toContain("Loading data…");
          expect(api.fetchRun).not.toHaveBeenCalled();
          expect(api.fetchApply).not.toHaveBeenCalled();
          metadataAvailable = true;
          await click(ui.container, "Retry Saved Views");
          await flushMetadata();
          expect(ui.container.textContent).not.toContain("Temporary metadata outage");
        }
        if (deleted) {
          expect(api.fetchApply).not.toHaveBeenCalled();
          expect(api.fetchRun).toHaveBeenCalledExactlyOnceWith(
            { sql: "SELECT * FROM data", datasetId: undefined },
            expect.any(AbortSignal),
          );
          expect(ui.container.textContent).toContain("This shared view was deleted.");
          expect(ui.container.querySelector("#query-heading")?.textContent).toBe("Query");
          let finishRerun!: (value: Awaited<ReturnType<ViewerApi["fetchRun"]>>) => void;
          vi.mocked(api.fetchRun).mockReturnValueOnce(
            new Promise((resolve) => {
              finishRerun = resolve;
            }),
          );
          await act(async () => {
            button(ui.container, "Run")!.click();
          });
          expect(ui.container.textContent).not.toContain("This shared view was deleted.");
          await act(async () => {
            finishRerun({
              result_id: "rerun-result",
              block: { columns: [{ name: "id", data_type: "BIGINT" }], rows: [[1]], start_row: 0, end_of_result: true },
            });
          });
          expect(ui.container.textContent).not.toContain("This shared view was deleted.");
        } else {
          expect(api.fetchRun).not.toHaveBeenCalled();
          expect(api.fetchApply).toHaveBeenCalledExactlyOnceWith(view.definition, expect.any(AbortSignal));
          expect(ui.container.querySelector("#query-heading")?.textContent).toBe("Query · Shared Orders · Shared");
        }
        expect(ui.container.querySelector(".viewer__result-pane")?.hasAttribute("hidden")).toBe(false);
      } finally {
        ui.unmount();
      }
    },
  );

  it.each([2, 100_001])(
    "restores a deleted workbook view's dataset with normal startup limits (%s rows)",
    async (rowCount) => {
      const next = { ...selected, row_count: rowCount };
      const api = fakeApi(next);
      api.state = fakeStateApi({
        sessionKey: `deleted-excel-${rowCount}`,
        load: vi.fn(async () => ({
          scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
          preferences: { theme: "dark" as const, revision: 0 },
          views: [],
          initial_view: {
            source: { file_id: "F1", workbook: { sheet_id: "1", table_name: "OrdersData", has_headers: true } },
            view: null,
          },
        })),
      });
      const ui = await mount(api);
      try {
        await flushMetadata();
        expect(api.workbook!.select).toHaveBeenCalledOnce();
        expect(ui.container.querySelector(".workbook-picker")).toBeNull();
        expect(ui.container.textContent).toContain("This shared view was deleted.");
        if (rowCount > 100_000) {
          expect(api.fetchRun).not.toHaveBeenCalled();
          expect(ui.container.textContent).toContain("Selection imported.");
        } else
          expect(api.fetchRun).toHaveBeenCalledExactlyOnceWith(
            { sql: "SELECT * FROM data", datasetId: next.dataset_id },
            expect.any(AbortSignal),
          );
      } finally {
        ui.unmount();
      }
    },
  );

  it("completes direct controller restoration while the workbook chooser is open", async () => {
    const api = fakeApi();
    const ui = await mount(api);
    try {
      await confirmSelection(ui.container);
      await click(ui.container, "Change Dataset");
      const viewer = captured.viewer!;
      act(() => {
        viewer.bindSource("F1");
      });
      const definition = viewer.getDefinition()!;
      let finish!: (response: Awaited<ReturnType<ViewerApi["fetchApply"]>>) => void;
      vi.mocked(api.fetchApply).mockReturnValueOnce(
        new Promise((resolve) => {
          finish = resolve;
        }),
      );
      let pending!: ReturnType<typeof viewer.applyView>;
      await act(async () => {
        pending = viewer.applyView(definition);
      });
      expect(
        ui.container.querySelector<HTMLInputElement>('[role="combobox"][aria-label="View"]')?.hasAttribute("disabled"),
      ).toBe(true);
      await act(async () => {
        finish({
          result_id: "direct",
          dataset: selected,
          block: { columns: selected.columns, rows: [["001"]], start_row: 0, end_of_result: true },
        });
        expect((await pending).status).toBe("success");
      });
      expect(ui.container.querySelector(".workbook-picker")).toBeNull();
      expect(ui.container.querySelector('[data-result-id="direct"]')?.parentElement?.hasAttribute("hidden")).toBe(
        false,
      );
      expect(ui.container.textContent).not.toContain("Loading data…");
    } finally {
      ui.unmount();
    }
  });
  it("suppresses the default query when source identification finishes during restoration", async () => {
    const api = fakeApi();
    const view = savedViewFactory.build({
      id: "saved",
      name: "Saved Orders",
      definition: { sql: "SELECT id FROM data LIMIT 1" },
    });
    api.state = fakeStateApi({
      sessionKey: "restoration-race",
      load: vi.fn(async () => ({
        scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
        preferences: { theme: "dark" as const, revision: 0 },
        views: [view],
      })),
    });
    let identify!: (source: Awaited<ReturnType<ViewerApi["fetchSource"]>>) => void;
    let finish!: (response: Awaited<ReturnType<ViewerApi["fetchApply"]>>) => void;
    vi.mocked(api.fetchSource).mockImplementation(
      () =>
        new Promise((resolve) => {
          identify = resolve;
        }),
    );
    vi.mocked(api.fetchApply).mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const ui = await mount(api, true);
    try {
      await flushMetadata();
      const views = ui.container.querySelector<HTMLInputElement>('input[aria-label="Saved Views"]')!;
      expect(views.disabled).toBe(false);
      await _chooseControlOption(views, `private:${view.id}`);
      expect(button(ui.container, "Open View")).toBeUndefined();
      expect(api.fetchApply).toHaveBeenCalledExactlyOnceWith(view.definition, expect.any(AbortSignal));
      await act(async () => identify({ kind: "generated", filename: "orders.parquet" }));
      expect(api.fetchRun).not.toHaveBeenCalled();
      await act(async () =>
        finish({
          result_id: "restored",
          block: { columns: selected.columns, rows: [["001"]], start_row: 0, end_of_result: true },
          dataset: null,
        }),
      );
      expect(api.fetchRun).not.toHaveBeenCalled();
      expect(ui.container.querySelector("#query-heading")?.textContent).toBe("Query · Saved Orders · Private");
      expect(ui.container.textContent).not.toContain("Opened “Saved Orders”.");
      expect(ui.container.querySelector<HTMLTextAreaElement>('textarea[aria-label="SQL query"]')?.value).toBe(
        view.definition.sql,
      );
      expect(ui.container.textContent).not.toContain("Loading data…");
    } finally {
      ui.unmount();
    }
  });

  it("saves executed SQL and reopens its workbook selection after a fresh mount", async () => {
    const api = fakeApi();
    let records: SavedView[] = [];
    api.state = fakeStateApi({
      sessionKey: "saved-view-test",
      load: vi.fn(async () => ({
        scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
        preferences: { theme: "light" as const, revision: 1 },
        views: records,
      })),
      saveView: vi.fn(async (request) => {
        const view: SavedView = {
          kind: "private",
          id: "view-1",
          name: request.name,
          definition: request.definition,
          revision: 1,
        };
        records = [view];
        return view;
      }),
    });
    let ui = await mount(api);
    try {
      await flushMetadata();
      await confirmSelection(ui.container);
      await editSql(ui.container, "SELECT count(*) FROM data");
      const name = ui.container.querySelector<HTMLInputElement>('[aria-label="View Name"]')!;
      await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(name, "Orders View");
        name.dispatchEvent(new Event("input", { bubbles: true }));
      });
      await click(ui.container, "Save View");
      expect(records[0].definition.sql).toBe("SELECT * FROM data");
      expect(records[0].definition.source.workbook).toEqual({
        sheet_id: "1",
        table_name: "OrdersData",
        has_headers: true,
      });
      expect(JSON.stringify(records[0].definition)).not.toContain(selected.dataset_id);
      ui.unmount();
      vi.mocked(api.fetchRun).mockClear();
      vi.mocked(api.workbook!.select).mockClear();
      ui = await mount(api);
      await flushMetadata();
      expect(api.fetchRun).not.toHaveBeenCalled();
      const views = ui.container.querySelector<HTMLInputElement>('input[aria-label="Saved Views"]')!;
      await _chooseControlOption(views, `private:${records[0].id}`);
      expect(api.workbook!.select).not.toHaveBeenCalled();
      expect(api.fetchApply).toHaveBeenCalledExactlyOnceWith(records[0].definition, expect.any(AbortSignal));
      expect(api.fetchRun).not.toHaveBeenCalled();
      expect(ui.container.querySelector<HTMLTextAreaElement>('textarea[aria-label="SQL query"]')?.value).toBe(
        "SELECT * FROM data",
      );
      expect(ui.container.querySelector("main")?.classList.contains("viewer--light")).toBe(true);
      expect(ui.container.querySelector("#query-heading")?.textContent).toBe("Query · Orders View · Private");
      const activeViews = ui.container.querySelector<HTMLInputElement>('input[aria-label="Saved Views"]')!;
      expect(activeViews.value).toBe(records[0].name);

      const result = ui.container.querySelector(".viewer__result-pane");
      await _chooseControlOption(activeViews, "");
      expect(api.fetchApply).toHaveBeenCalledOnce();
      expect(ui.container.querySelector<HTMLInputElement>('[aria-label="View Name"]')?.value).toBe("");
      expect(ui.container.querySelector("#query-heading")?.textContent).toBe("Query");
      expect(ui.container.querySelector(".viewer__result-pane")).toBe(result);

      vi.mocked(api.fetchApply).mockRejectedValueOnce(new Error("Saved filter column is missing"));
      await _chooseControlOption(activeViews, `private:${records[0].id}`);
      expect(ui.container.textContent).toContain("Saved filter column is missing");
      expect(activeViews.value).toBe("New View");
      expect(ui.container.querySelector<HTMLInputElement>('[aria-label="View Name"]')?.value).toBe("");
      expect(ui.container.querySelector(".viewer__result-pane")).toBe(result);
      expect(button(ui.container, "Save View")).toBeDefined();
    } finally {
      ui.unmount();
    }
  });

  it("keeps private deletion unavailable without changing the selected view or result", async () => {
    const api = fakeApi();
    vi.mocked(api.fetchSource).mockResolvedValue({ kind: "generated", filename: "orders.parquet" });
    const view = savedViewFactory.build({
      name: "Active Orders",
      revision: 3,
    });
    let records = [view];
    api.state = fakeStateApi({
      sessionKey: "delete-view-test",
      load: vi.fn(async () => ({
        scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
        preferences: { theme: "dark" as const, revision: 0 },
        views: records,
      })),
      deleteView: vi.fn(async (request) => {
        records = records.filter((record) => record.id !== request.view_id);
        return { id: request.view_id };
      }),
    });
    const ui = await mount(api);
    try {
      await flushMetadata();
      expect(button(ui.container, "Delete Private View")).toBeUndefined();
      const views = ui.container.querySelector<HTMLInputElement>('input[aria-label="Saved Views"]')!;
      await _chooseControlOption(views, `private:${view.id}`);
      expect(ui.container.querySelector("#query-heading")?.textContent).toBe("Query · Active Orders · Private");
      expect(ui.container.textContent).not.toContain("Opened “Active Orders”.");
      expect(button(ui.container, "Update Private View")).toBeDefined();
      await click(ui.container, "View Actions");
      const deleteButton = button(ui.container, "Delete Private View")!;
      expect(deleteButton.closest('[role="menu"]')).not.toBeNull();
      expect(deleteButton.disabled).toBe(true);
      const result = ui.container.querySelector(".viewer__result-pane");

      await act(async () => deleteButton.click());
      expect(api.state!.deleteView).not.toHaveBeenCalled();
      expect(ui.container.querySelector("#query-heading")?.textContent).toBe("Query · Active Orders · Private");
      expect(ui.container.querySelector<HTMLInputElement>('input[aria-label="Saved Views"]')?.value).toBe(view.name);
      expect(ui.container.querySelector(".viewer__result-pane")).toBe(result);
      expect(records).toEqual([view]);

      expect(api.fetchApply).toHaveBeenCalledOnce();
      expect(api.fetchRun).toHaveBeenCalledOnce();
    } finally {
      ui.unmount();
    }
  });

  it("clears cached records and pending requests when the authenticated session changes", async () => {
    const first = fakeApi();
    const second = fakeApi();
    let finish!: (data: StoredViewerState) => void;
    first.state = fakeStateApi({
      sessionKey: "first",
      load: vi.fn(
        () =>
          new Promise<StoredViewerState>((resolve) => {
            finish = resolve;
          }),
      ),
    });
    second.state = fakeStateApi({
      sessionKey: "second",
      load: vi.fn(async () => ({
        scope: { team_id: "T2", user_id: "U2", file_id: "F2" },
        preferences: { theme: "dark" as const, revision: 0 },
        views: [],
      })),
    });
    const ui = await mount(first);
    try {
      const firstSignal = vi.mocked(first.state!.load).mock.calls[0][0]!;
      await act(async () => ui.rerender(<App api={second} />));
      expect(firstSignal.aborted).toBe(true);
      await act(async () =>
        finish({
          scope: { team_id: "T1", user_id: "U1", file_id: "F1" },
          preferences: { theme: "light", revision: 1 },
          views: [],
        }),
      );
      await flushMetadata();
      expect(ui.container.querySelector("main")?.classList.contains("viewer--dark")).toBe(true);
      expect(second.state!.load).toHaveBeenCalledOnce();
    } finally {
      ui.unmount();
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
    fetchRun: vi.fn(async () =>
      queryRunResponseFactory.build({
        result_id: "b".repeat(32),
        block: { columns: selected.columns, rows: [["001"]] },
      }),
    ),
    fetchRows: vi.fn(),
    fetchJson: vi.fn(),
    fetchExport: vi.fn(),
    fetchValues: vi.fn(),
    fetchApply: vi.fn(async () => ({
      result_id: "d".repeat(32),
      block: { columns: dataset.columns, rows: [["001"]], start_row: 0, end_of_result: true },
      dataset,
    })),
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

function fakeStateApi(options: Pick<ViewerStateApi, "sessionKey" | "load"> & Partial<ViewerStateApi>): ViewerStateApi {
  return {
    ...options,
    saveView: options.saveView ?? vi.fn(),
    deleteView: options.deleteView ?? vi.fn(),
    savePreferences: options.savePreferences ?? vi.fn(),
  };
}

async function mount(api: ViewerApi, strict = false, recovery?: ViewerRecovery): Promise<RenderResult> {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  let ui!: RenderResult;
  await act(async () => {
    ui = render(
      strict ? (
        <StrictMode>
          <App api={api} recovery={recovery} />
        </StrictMode>
      ) : (
        <App api={api} recovery={recovery} />
      ),
    );
  });
  return ui;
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

async function editSql(container: HTMLElement, sql: string) {
  const editor = container.querySelector<HTMLTextAreaElement>('textarea[aria-label="SQL query"]')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(editor, sql);
    editor.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

async function flushMetadata() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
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

async function _chooseControlOption(control: HTMLInputElement, value: string): Promise<void> {
  expect(control).not.toBeNull();
  expect(control.disabled).toBe(false);
  if (control.getAttribute("aria-expanded") !== "true") await act(async () => control.click());
  const option = [...document.querySelectorAll<HTMLElement>('[role="option"]')].find(
    (item) => item.getAttribute("value") === value,
  );
  expect(option).toBeDefined();
  await act(async () => option!.click());
}
