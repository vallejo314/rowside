import _ from "lodash";
import type { QueryRunResponse, ResultSchema, ResultViewState, ViewerApi } from "../api/contracts";
import type { WorkbookDataset, WorkbookSelection } from "../workbook/contracts";
import type { ColumnLayout, SavedViewDefinition, ViewOperationOutcome } from "./contracts";
import { createViewerQueryState, viewerQueryReducer, type ViewerQueryState } from "./queryState";
import {
  validateColumnLayout,
  validateDefinition,
  validateGridState,
  validateSql,
  validateWorkbookSelection,
} from "./validation";

export const DEFAULT_SQL = "SELECT * FROM data";
const EMPTY_GRID: ResultViewState = { sorts: [], filters: {} };

export type ViewerSnapshot = ViewerQueryState & {
  revision: number;
  fileId: string | null;
  dataset: WorkbookDataset | null;
  selection: WorkbookSelection | null;
  grid: ResultViewState;
  columns: ColumnLayout[];
  resultView: "table" | "json";
  operation: "run" | "restore" | "select" | null;
  gridGeneration: number;
  firstBlockState: ResultViewState;
  choosingDataset: boolean;
  startupError: string | null;
};

/** Coordinate viewer actions independently of React controls and persistence. */
export class ViewerController {
  private _state: ViewerSnapshot = {
    ...createViewerQueryState(DEFAULT_SQL),
    revision: 0,
    fileId: null,
    dataset: null,
    selection: null,
    grid: EMPTY_GRID,
    columns: [],
    resultView: "table",
    operation: null,
    gridGeneration: 0,
    firstBlockState: EMPTY_GRID,
    choosingDataset: false,
    startupError: null,
  };
  private _listeners = new Set<() => void>();
  private _request: AbortController | null = null;
  private _attempt = 0;

  constructor(private readonly _api: ViewerApi) {}

  subscribe = (listener: () => void) => {
    this._listeners.add(listener);
    return () => {
      this._listeners.delete(listener);
    };
  };

  getSnapshot = (): ViewerSnapshot => this._state;

  getViewState = () => {
    const { revision, sqlDraft, fileId, selection, queryResult, grid, columns, resultView } = this._state;
    return structuredClone({
      revision,
      sqlDraft,
      source: { file_id: fileId, workbook: selection },
      executedSql: queryResult?.sql ?? null,
      grid,
      columns,
      resultView,
    });
  };

  getDefinition = (): SavedViewDefinition | null => {
    const { fileId, selection, queryResult, grid, columns, resultView } = this._state;
    if (!fileId || !queryResult) return null;
    return structuredClone({
      version: 1,
      source: { file_id: fileId, workbook: selection },
      sql: queryResult.sql,
      grid,
      columns,
      result_view: resultView,
    });
  };

  bindSource = (fileId: string) => {
    if (this._exclusive()) return this._busy();
    if (fileId !== this._state.fileId) this._commit({ fileId });
    return this._success();
  };

  setSqlDraft = (sql: string, expectedRevision?: number): ViewOperationOutcome => {
    if (!this._matches(expectedRevision)) return this._conflict();
    if (this._exclusive()) return this._busy();
    if (sql !== this._state.sqlDraft) this._commit(viewerQueryReducer(this._state, { type: "setSqlDraft", sql }));
    return this._success();
  };

  setResultView = (resultView: "table" | "json", expectedRevision?: number): ViewOperationOutcome => {
    if (!this._matches(expectedRevision)) return this._conflict();
    if (this._exclusive()) return this._busy();
    if (resultView !== "table" && resultView !== "json") return { status: "error", message: "Invalid result view." };
    if (resultView !== this._state.resultView) this._commit({ resultView });
    return this._success();
  };

  setGridState = (grid: ResultViewState, expectedRevision?: number): ViewOperationOutcome => {
    if (!this._matches(expectedRevision)) return this._conflict();
    if (this._exclusive()) return this._busy();
    try {
      validateGridState(grid, this._state.queryResult?.firstBlock ?? { columns: [] });
    } catch (error) {
      return { status: "error", message: _errorMessage(error) };
    }
    if (!_.isEqual(grid, this._state.grid))
      this._commit({ grid: structuredClone(grid), gridGeneration: this._state.gridGeneration + 1 });
    return this._success();
  };

  observeGridState = (grid: ResultViewState, generation: number, resultId: string) => {
    if (!this._observing(generation, resultId)) return;
    try {
      validateGridState(grid, this._state.queryResult!.firstBlock);
    } catch {
      return;
    }
    if (!_.isEqual(grid, this._state.grid)) this._commit({ grid: structuredClone(grid) });
  };

  setColumnLayout = (columns: ColumnLayout[], expectedRevision?: number): ViewOperationOutcome => {
    if (!this._matches(expectedRevision)) return this._conflict();
    if (this._exclusive()) return this._busy();
    try {
      validateColumnLayout(columns);
    } catch (error) {
      return { status: "error", message: _errorMessage(error) };
    }
    this._commit({
      columns: reconcileColumnLayout(columns, this._state.queryResult?.firstBlock ?? { columns: [] }),
      gridGeneration: this._state.gridGeneration + 1,
    });
    return this._success();
  };

  observeColumnLayout = (columns: ColumnLayout[], generation: number, resultId: string) => {
    if (!this._observing(generation, resultId)) return;
    try {
      validateColumnLayout(columns);
    } catch {
      return;
    }
    if (!_.isEqual(columns, this._state.columns)) this._commit({ columns: structuredClone(columns) });
  };

  setDatasetChooser = (choosingDataset: boolean): ViewOperationOutcome => {
    if (this._exclusive()) return this._busy();
    this._publish({ choosingDataset });
    return this._success();
  };

  selectDataset = (dataset: WorkbookDataset, selection: WorkbookSelection): ViewOperationOutcome => {
    if (this._exclusive()) return this._busy();
    this._cancel();
    this._acceptDataset(dataset, selection);
    return this._success();
  };

  importDataset = async (selection: WorkbookSelection): Promise<ViewOperationOutcome> => {
    if (this._exclusive()) return this._busy();
    if (!this._api.workbook) return { status: "error", message: "Workbook selection is unavailable." };
    try {
      selection = structuredClone(selection);
      validateWorkbookSelection(selection);
    } catch (error) {
      return { status: "error", message: _errorMessage(error) };
    }
    const request = this._begin("select");
    try {
      const dataset = await this._api.workbook.select(selection, request.controller.signal);
      if (!this._current(request)) return { status: "cancelled" };
      this._acceptDataset(dataset, selection);
      return this._success();
    } catch (error) {
      return this._current(request) ? { status: "error", message: _errorMessage(error) } : { status: "cancelled" };
    } finally {
      this._finish(request);
    }
  };

  /** Abort requests when this viewer session is unmounted. */
  disconnect = () => this._cancel();

  loadDefaultQuery = async (signal?: AbortSignal) => {
    if (this._exclusive()) return this._busy();
    const pending = this.runQuery(DEFAULT_SQL, undefined, signal);
    const attempt = this._attempt;
    const outcome = await pending;
    if (attempt === this._attempt && outcome.status === "error" && !signal?.aborted)
      this._publish({ startupError: outcome.message });
    return outcome;
  };

  runQuery = async (
    sql = this._state.sqlDraft,
    expectedRevision?: number,
    signal?: AbortSignal,
  ): Promise<ViewOperationOutcome> => {
    if (!this._matches(expectedRevision)) return this._conflict();
    if (this._exclusive()) return this._busy();
    try {
      validateSql(sql);
    } catch (error) {
      return { status: "error", message: _errorMessage(error) };
    }
    const { dataset } = this._state;
    const request = this._begin("run");
    const abort = () => request.controller.abort();
    signal?.addEventListener("abort", abort, { once: true });
    if (signal?.aborted) abort();
    try {
      const response = await this._api.fetchRun(sql, request.controller.signal, dataset?.dataset_id);
      if (!this._current(request)) return { status: "cancelled" };
      this._accept(response, sql, dataset, EMPTY_GRID, this._state.columns);
      return this._success();
    } catch (error) {
      return this._current(request) ? { status: "error", message: _errorMessage(error) } : { status: "cancelled" };
    } finally {
      signal?.removeEventListener("abort", abort);
      this._finish(request);
    }
  };

  applyView = async (definition: SavedViewDefinition, expectedRevision?: number): Promise<ViewOperationOutcome> => {
    if (!this._matches(expectedRevision)) return this._conflict();
    if (this._exclusive()) return this._busy();
    try {
      definition = structuredClone(definition);
      validateDefinition(definition);
    } catch (error) {
      return { status: "error", message: _errorMessage(error) };
    }
    if (definition.version !== 1 || definition.source.file_id !== this._state.fileId) {
      return { status: "error", message: "This saved view belongs to a different file or format version." };
    }
    const request = this._begin("restore");
    try {
      const response = await this._api.fetchApply(definition, request.controller.signal);
      if (!this._current(request)) return { status: "cancelled" };
      this._accept(response, definition.sql, response.dataset, definition.grid, definition.columns, {
        sqlDraft: definition.sql,
        selection: structuredClone(definition.source.workbook),
        resultView: definition.result_view,
        choosingDataset: false,
      });
      return this._success();
    } catch (error) {
      if (!this._current(request)) return { status: "cancelled" };
      return { status: "error", message: _errorMessage(error) };
    } finally {
      this._finish(request);
    }
  };

  private _matches(expected?: number) {
    return expected === undefined || expected === this._state.revision;
  }
  private _busy(): ViewOperationOutcome {
    return { status: "error", message: "Wait for the current view operation to finish." };
  }
  private _exclusive() {
    return this._state.operation === "restore" || this._state.operation === "select";
  }
  private _observing(generation: number, resultId: string) {
    return (
      !this._exclusive() && generation === this._state.gridGeneration && resultId === this._state.queryResult?.resultId
    );
  }
  private _cancel() {
    ++this._attempt;
    this._request?.abort();
    this._request = null;
    this._publish({ operation: null });
  }
  private _success(): ViewOperationOutcome {
    return { status: "success", revision: this._state.revision };
  }
  private _conflict(): ViewOperationOutcome {
    return { status: "conflict", revision: this._state.revision };
  }
  private _begin(operation: "run" | "restore" | "select") {
    this._cancel();
    const controller = new AbortController();
    this._request = controller;
    this._publish({ operation, startupError: null });
    return { controller, attempt: this._attempt };
  }
  private _current(request: { controller: AbortController; attempt: number }) {
    return !request.controller.signal.aborted && request.attempt === this._attempt;
  }
  private _finish(request: { controller: AbortController; attempt: number }) {
    if (request.attempt === this._attempt) {
      this._request = null;
      this._publish({ operation: null });
    }
  }
  private _accept(
    response: QueryRunResponse,
    sql: string,
    dataset: WorkbookDataset | null,
    grid: ResultViewState,
    columns: ColumnLayout[],
    extra: Partial<ViewerSnapshot> = {},
  ) {
    this._commit({
      ...viewerQueryReducer(this._state, {
        type: "querySucceeded",
        sql,
        datasetId: dataset?.dataset_id ?? null,
        response,
      }),
      dataset,
      grid: structuredClone(grid),
      columns: reconcileColumnLayout(columns, response.block),
      firstBlockState: structuredClone(grid),
      startupError: null,
      gridGeneration: this._state.gridGeneration + 1,
      ...extra,
    });
  }
  private _acceptDataset(dataset: WorkbookDataset, selection: WorkbookSelection) {
    this._commit({
      ...createViewerQueryState(DEFAULT_SQL),
      dataset: structuredClone(dataset),
      selection: structuredClone(selection),
      grid: EMPTY_GRID,
      columns: [],
      resultView: "table",
      firstBlockState: EMPTY_GRID,
      choosingDataset: false,
      startupError: null,
    });
  }
  private _commit(next: Partial<ViewerSnapshot>) {
    this._publish({ ...next, revision: this._state.revision + 1 });
  }
  private _publish(next: Partial<ViewerSnapshot>) {
    this._state = { ...this._state, ...next };
    for (const listener of this._listeners) listener();
  }
}

export function reconcileColumnLayout(layout: ColumnLayout[], schema: ResultSchema): ColumnLayout[] {
  const types = new Map(schema.columns.map((column) => [column.name, column.data_type]));
  const retained = layout.filter((column) => types.get(column.column) === column.data_type);
  const known = new Set(retained.map((column) => column.column));
  return [
    ...structuredClone(retained),
    ...schema.columns
      .filter((column) => !known.has(column.name))
      .map((column) => ({
        column: column.name,
        data_type: column.data_type,
        width: 120,
        flex: 1,
        hidden: false,
        pinned: null,
      })),
  ];
}

function _errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Could not update the view.";
}
