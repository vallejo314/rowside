import { describe, expect, it, vi } from "vitest";
import type { QueryRunResponse, ViewerApi } from "../api/types";
import { queryRunResponseFactory } from "../api/testFactories";
import type { WorkbookDataset, WorkbookSelection } from "../workbook/types";
import { workbookDatasetFactory } from "../workbook/testFactories";
import type { JsonPosition, SavedView, SavedViewDefinition, ViewOperationOutcome } from "./types";
import { DEFAULT_SQL, ViewerController } from "./ViewerController";
import { savedViewFactory } from "./testFactories";

type InvalidCommand = {
  name: string;
  run: (viewer: ViewerController) => ViewOperationOutcome | Promise<ViewOperationOutcome>;
};

const block = {
  columns: [{ name: "status", data_type: "VARCHAR" }],
  rows: [["open"]],
  start_row: 0,
  end_of_result: true,
};
const selection: WorkbookSelection = { sheet_id: "1", table_name: "Orders", has_headers: true };
const dataset = workbookDatasetFactory.build({
  dataset_id: "new-dataset",
  rectangle: { top: 1, left: 1, bottom: 2, right: 1 },
  columns: block.columns,
  row_count: 1,
});
const definition: SavedViewDefinition = {
  version: 1,
  source: { file_id: "F1", workbook: null },
  sql: "SELECT * FROM data LIMIT 10",
  grid: { sorts: [{ column: "status", direction: "desc" }], filters: { status: { kind: "values", values: ["open"] } } },
  columns: [{ column: "status", data_type: "VARCHAR", width: 240, flex: null, hidden: false, pinned: "left" }],
  result_view: "json",
};

describe("JSON reading position", () => {
  it.each([0, false, ""])("rejects falsy non-object JSON recovery position %j", async (value) => {
    const { api, viewer } = setup();
    await viewer.loadInitialQuery();
    const snapshot = viewer.getSnapshot();
    expect((await viewer.recoverFileQuery({ jsonPosition: value as unknown as JsonPosition })).status).toBe("error");
    expect(viewer.getSnapshot()).toBe(snapshot);
    expect(api.fetchRun).toHaveBeenCalledOnce();
  });

  it("retains position across Table toggles and failed runs, then resets it for new queries and filters", async () => {
    const { viewer, api } = setup();
    await viewer.runQuery();
    viewer.setResultView("json");
    let state = viewer.getSnapshot();
    viewer.observeJsonPosition({ row: 20, offset: 0.5 }, state.jsonGeneration, state.queryResult!.resultId, state.grid);
    viewer.setResultView("table");
    viewer.setResultView("json");
    expect(viewer.getSnapshot().jsonPosition).toEqual({ row: 20, offset: 0.5 });
    vi.mocked(api.fetchRun).mockRejectedValueOnce(new Error("Invalid SQL"));
    await viewer.runQuery("SELECT bad");
    expect(viewer.getSnapshot().jsonPosition).toEqual({ row: 20, offset: 0.5 });
    await viewer.runQuery();
    expect(viewer.getSnapshot().jsonPosition).toBeNull();
    state = viewer.getSnapshot();
    viewer.observeJsonPosition({ row: 20, offset: 0.5 }, state.jsonGeneration, state.queryResult!.resultId, state.grid);
    viewer.setGridState({ sorts: [{ column: "status", direction: "desc" }], filters: {} });
    expect(viewer.getSnapshot().jsonPosition).toBeNull();
  });

  it("ignores observations from a prior JSON session, hidden view or old filter", async () => {
    const { viewer } = setup();
    await viewer.runQuery();
    viewer.setResultView("json");
    const old = viewer.getSnapshot();
    await viewer.runQuery();
    viewer.observeJsonPosition({ row: 20, offset: 0.5 }, old.jsonGeneration, old.queryResult!.resultId, old.grid);
    expect(viewer.getSnapshot().jsonPosition).toBeNull();
    let state = viewer.getSnapshot();
    viewer.setResultView("table");
    viewer.observeJsonPosition({ row: 20, offset: 0.5 }, state.jsonGeneration, state.queryResult!.resultId, state.grid);
    expect(viewer.getSnapshot().jsonPosition).toBeNull();
    viewer.setResultView("json");
    viewer.setGridState({ sorts: [{ column: "status", direction: "desc" }], filters: {} });
    state = viewer.getSnapshot();
    viewer.observeJsonPosition({ row: 20, offset: 0.5 }, state.jsonGeneration, state.queryResult!.resultId, old.grid);
    expect(viewer.getSnapshot().jsonPosition).toBeNull();
  });
});

describe("shared viewer operations", () => {
  it.each(["file", undefined] as const)("shares an unchanged file view with source kind %s", async (kind) => {
    const { api, viewer } = setup();
    await viewer.runQuery();
    const record = savedViewFactory.build({ definition: { ...viewer.getDefinition()!, source: { kind } } });
    expect((await viewer.saveView(async () => record, record.name)).status).toBe("success");
    const publisher = vi.fn(async () => ({ ...record, kind: "shared" as const, id: "b".repeat(32) }));
    expect((await viewer.shareView(publisher, record.name, "c".repeat(32))).status).toBe("success");
    expect(publisher).toHaveBeenCalledOnce();
    expect(api.fetchApply).not.toHaveBeenCalled();
  });

  it("keeps record mutations exclusive and publishes the selected update target", async () => {
    const { viewer } = setup();
    await viewer.runQuery();
    const record = savedViewFactory.build({ definition: viewer.getDefinition()! });
    let finish!: (view: SavedView) => void;
    const saving = viewer.saveView(
      async () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
      "Orders",
    );
    expect(viewer.setSqlDraft("SELECT 99").status).toBe("error");
    expect(viewer.setResultView("json").status).toBe("error");
    expect((await viewer.runQuery()).status).toBe("error");
    finish(record);
    expect((await saving).status).toBe("success");
    expect(viewer.getViewState().activeView).toEqual({ kind: "private", id: record.id, revision: 1 });
    viewer.setSqlDraft("SELECT unfinished");
    const publisher = vi.fn();
    expect((await viewer.shareView(publisher, "Orders", "b".repeat(32))).status).toBe("error");
    expect(publisher).not.toHaveBeenCalled();
  });

  it("allows sharing after flex widths change with the viewport", async () => {
    const { viewer } = setup();
    const flexible = { ...definition, columns: [{ ...definition.columns[0], flex: 1, width: 120 }] };
    const record = savedViewFactory.build({ definition: flexible });
    await viewer.applySavedView(record);
    const snapshot = viewer.getSnapshot();
    viewer.observeColumnLayout(
      [{ ...flexible.columns[0], width: 500 }],
      snapshot.gridGeneration,
      snapshot.queryResult!.resultId,
    );
    const publisher = vi.fn(async () => ({ ...record, kind: "shared" as const, id: "b".repeat(32) }));
    expect((await viewer.shareView(publisher, "Orders", "c".repeat(32))).status).toBe("success");
    expect(viewer.getSnapshot().activeView?.kind).toBe("shared");
  });

  it("keeps reflow out of revision conflicts while preserving deliberate column resizes", async () => {
    const { viewer } = setup();
    const flexible = { ...definition, columns: [{ ...definition.columns[0], flex: 1, width: 120 }] };
    const record = savedViewFactory.build({ definition: flexible });
    await viewer.applySavedView(record);
    const before = viewer.getSnapshot();
    viewer.observeColumnLayout(
      [{ ...flexible.columns[0], width: 500 }],
      before.gridGeneration,
      before.queryResult!.resultId,
    );
    expect(viewer.getSnapshot().revision).toBe(before.revision);
    expect(viewer.getSnapshot().columns).toEqual(flexible.columns);
    expect((await viewer.applySavedView(record, before.revision)).status).toBe("success");
    const current = viewer.getSnapshot();
    viewer.observeColumnLayout(
      [{ ...flexible.columns[0], width: 240, flex: null }],
      current.gridGeneration,
      current.queryResult!.resultId,
    );
    expect(viewer.getSnapshot().columns[0]).toMatchObject({ width: 240, flex: null });
    expect((await viewer.applySavedView(record, current.revision)).status).toBe("conflict");
  });

  it.each([
    ["table", selection],
    ["range", { sheet_id: "1", rectangle: dataset.rectangle, has_headers: true }],
  ] as const)("shares a newly saved %s workbook view after server normalization", async (_kind, chosen) => {
    const { viewer } = setup();
    viewer.selectDataset(dataset, chosen);
    await viewer.runQuery();
    const save = vi.fn(async (_active: SavedView | null, name: string, definition: SavedViewDefinition) => {
      const workbook = definition.source.workbook!;
      return {
        kind: "private" as const,
        id: "a".repeat(32),
        revision: 1,
        name,
        definition: {
          ...definition,
          source: {
            ...definition.source,
            workbook: workbook.rectangle ? { ...workbook, table_name: null } : { ...workbook, rectangle: null },
          },
        },
      };
    });
    expect((await viewer.saveView(save, "Orders")).status).toBe("success");
    const publisher = vi.fn(async () => ({
      ...viewer.getSnapshot().activeView!,
      kind: "shared" as const,
      id: "b".repeat(32),
    }));
    expect((await viewer.shareView(publisher, "Orders", "c".repeat(32))).status).toBe("success");
    expect(publisher).toHaveBeenCalledOnce();
  });

  it("opens a newer shared definition returned by a confirmed publication retry", async () => {
    const { api, viewer } = setup();
    const original = savedViewFactory.build({ definition });
    await viewer.applySavedView(original);
    const newer: SavedView = {
      ...original,
      kind: "shared",
      id: "b".repeat(32),
      revision: 3,
      definition: { ...definition, sql: "SELECT status FROM data LIMIT 1" },
    };
    expect(
      (
        await viewer.shareView(
          vi.fn(async () => newer),
          "Orders",
          "c".repeat(32),
        )
      ).status,
    ).toBe("success");
    expect(viewer.getSnapshot().queryResult?.sql).toBe(newer.definition.sql);
    expect(viewer.getSnapshot().activeView).toEqual(newer);
    expect(api.fetchApply).toHaveBeenCalledTimes(2);
  });

  it("saves executed SQL independently of later draft edits and returns an isolated snapshot", async () => {
    const { viewer } = setup();
    await viewer.runQuery();
    viewer.setSqlDraft("SELECT count(*) FROM data");
    viewer.setGridState(definition.grid);
    const saved = viewer.getDefinition()!;
    expect(saved.sql).toBe(DEFAULT_SQL);
    expect(saved.grid).toEqual(definition.grid);
    saved.grid.filters = {};
    expect(viewer.getDefinition()!.grid).toEqual(definition.grid);
    expect(viewer.getViewState().sqlDraft).toBe("SELECT count(*) FROM data");
    expect(viewer.getViewState()).not.toHaveProperty("rows");
  });

  it("restores SQL, a filtered first block, layout, and mode together", async () => {
    const { api, viewer } = setup();
    await viewer.runQuery();
    const outcome = await viewer.applyView(definition, viewer.getViewState().revision);
    expect(outcome.status).toBe("success");
    expect(api.fetchApply).toHaveBeenCalledExactlyOnceWith(definition, expect.any(AbortSignal));
    expect(viewer.getSnapshot()).toMatchObject({
      sqlDraft: definition.sql,
      grid: definition.grid,
      firstBlockState: definition.grid,
      columns: definition.columns,
      resultView: "json",
      queryResult: { sql: definition.sql },
    });
    expect(viewer.getDefinition()).toEqual(definition);
    expect(api.fetchRows).not.toHaveBeenCalled();
  });

  it("preserves the working view when the server rejects an incompatible filter", async () => {
    const { api, viewer } = setup();
    await viewer.runQuery();
    const original = viewer.getDefinition();
    vi.mocked(api.fetchApply).mockRejectedValueOnce(new Error("Unknown filter column"));
    expect(await viewer.applyView(definition)).toEqual({ status: "error", message: "Unknown filter column" });
    expect(viewer.getDefinition()).toEqual(original);
    expect(viewer.getSnapshot().operation).toBeNull();
  });

  it("rejects delayed commands before issuing a request", async () => {
    const { api, viewer } = setup();
    const revision = viewer.getViewState().revision;
    viewer.setSqlDraft("SELECT 2");
    expect((await viewer.applyView(definition, revision)).status).toBe("conflict");
    expect((await viewer.runQuery("SELECT 1", revision)).status).toBe("conflict");
    expect(viewer.setSqlDraft("SELECT 1", revision).status).toBe("conflict");
    expect(api.fetchRun).not.toHaveBeenCalled();
    expect(api.fetchApply).not.toHaveBeenCalled();
  });

  it("blocks competing changes until a restore publishes the same result as the server", async () => {
    const { api, viewer } = setup();
    await viewer.runQuery();
    const original = viewer.getSnapshot();
    let finish!: (result: QueryRunResponse & { dataset: null }) => void;
    vi.mocked(api.fetchApply).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    const pending = viewer.applyView(definition);
    expect(viewer.setSqlDraft("SELECT 9").status).toBe("error");
    expect(viewer.setResultView("json").status).toBe("error");
    expect(viewer.setGridState(definition.grid).status).toBe("error");
    expect(viewer.setColumnLayout(definition.columns).status).toBe("error");
    expect(viewer.selectDataset(dataset, selection).status).toBe("error");
    expect((await viewer.importDataset(selection)).status).toBe("error");
    expect(viewer.setDatasetChooser(true).status).toBe("error");
    expect((await viewer.runQuery()).status).toBe("error");
    expect((await viewer.applyView(definition)).status).toBe("error");
    viewer.observeGridState(definition.grid, original.gridGeneration, original.queryResult!.resultId);
    expect(viewer.getSnapshot().revision).toBe(original.revision);
    finish({ result_id: "restored", block, dataset: null });
    expect((await pending).status).toBe("success");
    expect(viewer.getSnapshot().queryResult?.resultId).toBe("restored");
    expect(viewer.getSnapshot().sqlDraft).toBe(definition.sql);
    expect(api.fetchRun).toHaveBeenCalledOnce();
    expect(api.workbook!.select).not.toHaveBeenCalled();
  });

  it("keeps workbook imports and restores exclusive and owns the imported selection", async () => {
    const { api, viewer } = setup();
    let finish!: (dataset: WorkbookDataset) => void;
    vi.mocked(api.workbook!.select).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    viewer.setDatasetChooser(true);
    const supplied = structuredClone(selection);
    const pending = viewer.importDataset(supplied);
    supplied.table_name = "Changed";
    expect(viewer.getSnapshot().operation).toBe("select");
    expect((await viewer.applyView(definition)).status).toBe("error");
    expect((await viewer.runQuery()).status).toBe("error");
    expect(viewer.setDatasetChooser(false).status).toBe("error");
    expect(api.fetchApply).not.toHaveBeenCalled();
    finish(dataset);
    expect((await pending).status).toBe("success");
    expect(viewer.getSnapshot()).toMatchObject({ operation: null, selection, dataset, choosingDataset: false });
    expect((await viewer.applyView(definition)).status).toBe("success");
  });

  it("releases a cancelled import and ignores a late response while keeping the old result", async () => {
    const { api, viewer } = setup();
    const previous = { ...dataset, dataset_id: "old-dataset" };
    viewer.selectDataset(previous, selection);
    await viewer.runQuery();
    const result = viewer.getSnapshot().queryResult;
    let finish!: (dataset: WorkbookDataset) => void;
    vi.mocked(api.workbook!.select).mockReturnValueOnce(new Promise((resolve) => (finish = resolve)));
    viewer.setDatasetChooser(true);
    const controller = new AbortController();
    const pending = viewer.importDataset(selection, controller.signal);
    const requestSignal = vi.mocked(api.workbook!.select).mock.lastCall![1]!;
    controller.abort();
    expect(requestSignal.aborted).toBe(true);
    expect(viewer.getSnapshot().operation).toBeNull();
    expect(viewer.setDatasetChooser(false).status).toBe("success");
    finish(dataset);
    expect((await pending).status).toBe("cancelled");
    expect(viewer.getSnapshot()).toMatchObject({ dataset: previous, queryResult: result, choosingDataset: false });
  });

  it("does not start an import when its owner already cancelled", async () => {
    const { api, viewer } = setup();
    const controller = new AbortController();
    controller.abort();
    expect((await viewer.importDataset(selection, controller.signal)).status).toBe("cancelled");
    expect(api.workbook!.select).not.toHaveBeenCalled();
    expect(viewer.getSnapshot().operation).toBeNull();
  });

  it("cancels superseded queries while allowing edits during an ordinary Run", async () => {
    const { api, viewer } = setup();
    let finish!: (result: QueryRunResponse) => void;
    vi.mocked(api.fetchRun).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    const pending = viewer.runQuery("SELECT 1");
    const firstSignal = vi.mocked(api.fetchRun).mock.calls[0][1]!;
    expect((await viewer.runQuery("SELECT 2")).status).toBe("success");
    viewer.setSqlDraft("SELECT 3");
    finish({ result_id: "old", block });
    expect((await pending).status).toBe("cancelled");
    expect(firstSignal.aborted).toBe(true);
    expect(viewer.getDefinition()!.sql).toBe("SELECT 2");
    expect(viewer.getSnapshot().sqlDraft).toBe("SELECT 3");
  });

  it("preserves the previous workbook selection if the coordinated apply fails", async () => {
    const { api, viewer } = setup();
    const oldSelection = { ...selection, table_name: "Previous" };
    viewer.selectDataset({ ...dataset, dataset_id: "old-dataset" }, oldSelection);
    await viewer.runQuery();
    const original = viewer.getSnapshot().queryResult;
    vi.mocked(api.fetchApply).mockRejectedValueOnce(new Error("Bad SQL"));
    const workbookView = { ...definition, source: { file_id: "F1", workbook: selection } };
    expect((await viewer.applyView(workbookView)).status).toBe("error");
    expect(api.workbook!.select).not.toHaveBeenCalled();
    expect(viewer.getSnapshot().queryResult).toBe(original);
    expect(viewer.getSnapshot().selection).toEqual(oldSelection);
    expect(viewer.getSnapshot().dataset?.dataset_id).toBe("old-dataset");
    expect(api.fetchApply).toHaveBeenCalledExactlyOnceWith(workbookView, expect.any(AbortSignal));
  });

  it("opens a workbook view from the chooser without requiring an existing dataset", async () => {
    const { api, viewer } = setup();
    const workbookView = { ...definition, source: { file_id: "F1", workbook: selection } };
    viewer.setDatasetChooser(true);
    expect((await viewer.applyView(workbookView)).status).toBe("success");
    expect(api.workbook!.select).not.toHaveBeenCalled();
    expect(api.fetchApply).toHaveBeenCalledExactlyOnceWith(workbookView, expect.any(AbortSignal));
    expect(viewer.getSnapshot().dataset).toEqual(dataset);
    expect(viewer.getDefinition()).toEqual(workbookView);
    expect(viewer.getSnapshot().choosingDataset).toBe(false);
  });

  it("owns the restore input before awaiting the server and ignores events from an old grid", async () => {
    const { api, viewer } = setup();
    await viewer.runQuery();
    const previous = viewer.getSnapshot();
    let finish!: (result: QueryRunResponse & { dataset: null }) => void;
    vi.mocked(api.fetchApply).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    const supplied = structuredClone(definition);
    const pending = viewer.applyView(supplied);
    supplied.sql = "SELECT 99";
    supplied.grid.sorts = [];
    supplied.columns[0].width = 999;
    finish({ result_id: "restored", block, dataset: null });
    expect((await pending).status).toBe("success");
    viewer.observeGridState({ sorts: [], filters: {} }, previous.gridGeneration, previous.queryResult!.resultId);
    viewer.observeColumnLayout([], previous.gridGeneration, previous.queryResult!.resultId);
    expect(viewer.getDefinition()).toEqual(definition);
    expect(api.fetchApply).toHaveBeenCalledWith(definition, expect.any(AbortSignal));
  });

  it.each<InvalidCommand>([
    {
      name: "duplicate sort columns",
      run: (viewer) =>
        viewer.setGridState({ sorts: [definition.grid.sorts[0], definition.grid.sorts[0]], filters: {} }),
    },
    {
      name: "too many filter values",
      run: (viewer) =>
        viewer.setGridState({ sorts: [], filters: { status: { kind: "values", values: Array(26).fill("a") } } }),
    },
    {
      name: "duplicate layout columns",
      run: (viewer) => viewer.setColumnLayout([definition.columns[0], definition.columns[0]]),
    },
    {
      name: "nonfinite column width",
      run: (viewer) => viewer.setColumnLayout([{ ...definition.columns[0], width: Infinity }]),
    },
    {
      name: "negative column flex",
      run: (viewer) => viewer.setColumnLayout([{ ...definition.columns[0], flex: -1 }]),
    },
    {
      name: "duplicate sorts in a restored view",
      run: (viewer) =>
        viewer.applyView({
          ...definition,
          grid: { sorts: [definition.grid.sorts[0], definition.grid.sorts[0]], filters: {} },
        }),
    },
    { name: "oversized SQL", run: (viewer) => viewer.runQuery("x".repeat(32769)) },
  ])("rejects $name without changing state or contacting the server", async ({ run }) => {
    const { api, viewer } = setup();
    await viewer.runQuery();
    const original = viewer.getSnapshot();
    expect((await run(viewer)).status).toBe("error");
    expect(api.fetchApply).not.toHaveBeenCalled();
    expect(api.fetchRun).toHaveBeenCalledOnce();
    expect(viewer.getSnapshot()).toBe(original);
  });

  it("reconciles layout by column name and type and rejects incompatible programmatic filters", async () => {
    const { viewer } = setup();
    await viewer.runQuery();
    const stale = { ...definition.columns[0], data_type: "BIGINT", hidden: true };
    viewer.setColumnLayout([stale]);
    expect(viewer.getDefinition()!.columns[0]).toMatchObject({ data_type: "VARCHAR", hidden: false, flex: 1 });
    expect(viewer.setGridState({ sorts: [], filters: { missing: { kind: "values", values: [] } } }).status).toBe(
      "error",
    );
    expect(viewer.getSnapshot().grid.filters).toEqual({});
  });
});

function setup() {
  const api: ViewerApi = {
    fetchSource: vi.fn(),
    fetchSchema: vi.fn(),
    fetchRun: vi.fn(async () => queryRunResponseFactory.build({ result_id: "result", block })),
    fetchRows: vi.fn(),
    fetchValues: vi.fn(),
    fetchJson: vi.fn(),
    fetchExport: vi.fn(),
    fetchApply: vi.fn(async (view) => ({
      result_id: "applied",
      block,
      dataset: view.source.workbook ? dataset : null,
    })),
    workbook: { catalog: vi.fn(), preview: vi.fn(), inspect: vi.fn(), select: vi.fn(async () => dataset) },
  };
  const viewer = new ViewerController(api);
  viewer.bindSource("F1");
  return { api, viewer };
}
