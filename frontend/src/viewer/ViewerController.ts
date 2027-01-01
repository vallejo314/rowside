/**
 * External-store state machine coordinating file/workbook SQL runs, saved-view
 * operations, grid/column layout reconciliation, and reading-position tracking.
 */

import _ from "lodash";
import { INITIAL_ROW_BLOCK_SIZE, type QueryRunResponse, type ResultViewState, type ViewerApi } from "../api/types";
import type { WorkbookDataset, WorkbookSelection } from "../workbook/types";
import type {
  ColumnLayout,
  ReaderPosition,
  JsonPosition,
  QueryRecovery,
  ResultView,
  CopyToPrivateRequest,
  DeletedView,
  SavedSource,
  SavedView,
  SavedViewDefinition,
  SharedViewTarget,
  ShareViewRequest,
  ViewOperationOutcome,
} from "./types";
import { createViewerQueryState, viewerQueryReducer, type ViewerQueryState } from "./queryState";
import { reconcileColumnLayout } from "./columnLayout";
import {
  validateColumnLayout,
  validateDefinition,
  validateGridState,
  validateResultSettings,
  validateReaderPosition,
  validateJsonPosition,
  validateSql,
  validateWorkbookSelection,
} from "./validation";

type ViewerSnapshot = ViewerQueryState & {
  revision: number;
  fileId: string | null;
  dataset: WorkbookDataset | null;
  selection: WorkbookSelection | null;
  grid: ResultViewState;
  columns: ColumnLayout[];
  resultView: ResultView;
  position: ReaderPosition | null;
  jsonPosition: JsonPosition | null;
  jsonGeneration: number;
  operation: "run" | "restore" | "select" | "save" | "share" | "copy" | "delete" | null;
  gridGeneration: number;
  firstBlockState: ResultViewState;
  choosingDataset: boolean;
  startupError: string | null;
  activeView: SavedView | null;
  initialViewResolved: boolean;
  viewNotice: string | null;
};

const DEFAULT_SQL = "SELECT * FROM data";
const EMPTY_GRID: ResultViewState = { sorts: [], filters: {} };

/**
 * `useSyncExternalStore`-compatible controller for one file or workbook viewer session.
 *
 * Tracks SQL drafts, executed snapshots, workbook datasets, grid/column layout,
 * reading positions, and active saved views. Rejects overlapping mutations
 * while an exclusive operation is active (and rejects record saves, shares,
 * copies, or deletes during an active query run) with `{ status: "error" }`,
 * while cancelling superseded runs with `{ status: "cancelled" }`. Validates
 * inputs and optional `expectedRevision` checks (returning `{ status: "conflict" }`
 * on stale revisions) before mutating state or calling the API.
 */
class ViewerController {
  private _state: ViewerSnapshot = {
    ...createViewerQueryState(DEFAULT_SQL),
    revision: 0,
    fileId: null,
    dataset: null,
    selection: null,
    grid: EMPTY_GRID,
    columns: [],
    resultView: "table",
    position: null,
    jsonPosition: null,
    jsonGeneration: 0,
    operation: null,
    gridGeneration: 0,
    firstBlockState: EMPTY_GRID,
    choosingDataset: false,
    startupError: null,
    activeView: null,
    initialViewResolved: false,
    viewNotice: null,
  };
  private _listeners = new Set<() => void>();
  private _request: AbortController | null = null;
  private _attempt = 0;
  private _recoveryRevision = 0;
  private _initialRecoveryRevision = 0;
  private _initialAttempt = 0;

  constructor(private readonly _api: ViewerApi) {
    this._state.initialViewResolved = !_api.state;
  }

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
      activeView: this._state.activeView
        ? {
            kind: this._state.activeView.kind,
            id: this._state.activeView.id,
            revision: this._state.activeView.revision,
          }
        : null,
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

  clearSavedView = (): ViewOperationOutcome => {
    if (this._exclusive()) return this._busy();
    this._commit({ activeView: null, viewNotice: null });
    return this._success();
  };

  saveView = async (
    persist: (active: SavedView | null, name: string, definition: SavedViewDefinition) => Promise<SavedView>,
    name: string,
  ): Promise<ViewOperationOutcome> => {
    const definition = this.getDefinition();
    if (!definition) return { status: "error", message: "Run a query before saving a view." };
    const active = structuredClone(this._state.activeView);
    return this._changeRecord("save", () => persist(active, name, definition));
  };

  shareView = async (
    publish: (request: ShareViewRequest) => Promise<SavedView>,
    name: string,
    operationId: string,
  ): Promise<ViewOperationOutcome> => {
    const active = this._state.activeView;
    if (!active || active.kind !== "private") return { status: "error", message: "Select a private view to share." };
    if (!this._definitionMatches(active.definition) || this._state.sqlDraft !== active.definition.sql)
      return { status: "error", message: "Run and update your private view before sharing its changes." };
    const request: ShareViewRequest = {
      private_view_id: active.id,
      expected_revision: active.revision,
      name,
      operation_id: operationId,
    };
    return this._changeRecord("share", () => publish(request));
  };

  copyToPrivate = async (
    copy: (request: CopyToPrivateRequest) => Promise<SavedView>,
  ): Promise<ViewOperationOutcome> => {
    const active = this._state.activeView;
    if (!active || active.kind !== "shared") return { status: "error", message: "Select a shared view to copy." };
    const request = { shared_view_id: active.id, expected_revision: active.revision };
    return this._changeRecord("copy", () => copy(request));
  };

  deleteView = async (remove: (view: SavedView) => Promise<DeletedView>): Promise<ViewOperationOutcome> => {
    const active = structuredClone(this._state.activeView);
    if (!active) return { status: "error", message: "Select a saved view to delete." };
    return this._changeRecord("delete", async () => {
      await remove(active);
      return null;
    });
  };

  applySavedView = (view: SavedView, expectedRevision?: number) =>
    this.applyView(view.definition, expectedRevision, view);

  initializeView = async (target: SharedViewTarget | null) => {
    if (this._state.initialViewResolved) return;
    let outcome: ViewOperationOutcome = this._success();
    if (target?.view) outcome = await this.applySavedView(target.view);
    else if (target) outcome = await this.openDeletedView(target.source);
    if (outcome.status !== "cancelled") {
      this._initialRecoveryRevision = this._recoveryRevision;
      this._initialAttempt = this._attempt;
      this._publish({
        initialViewResolved: true,
        ...(outcome.status === "error" ? { startupError: outcome.message } : {}),
      });
    }
  };

  openDeletedView = async (source: SavedSource, expectedRevision?: number): Promise<ViewOperationOutcome> => {
    if (!this._matches(expectedRevision)) return this._conflict();
    if (this._exclusive()) return this._busy();
    if (source.file_id !== this._state.fileId)
      return { status: "error", message: "This view belongs to a different file." };
    this._cancel();
    this._commit({
      ...createViewerQueryState(DEFAULT_SQL),
      activeView: null,
      dataset: null,
      selection: null,
      grid: EMPTY_GRID,
      columns: [],
      firstBlockState: EMPTY_GRID,
      resultView: "table",
      position: null,
      jsonPosition: null,
      choosingDataset: false,
      viewNotice: "This shared view was deleted.",
    });
    const outcome = source.workbook ? await this.importDataset(source.workbook) : await this._executeQuery(DEFAULT_SQL);
    if (outcome.status !== "cancelled") this._publish({ viewNotice: "This shared view was deleted." });
    return outcome;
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

  /** Restore a cached draft before any new edit, Run, view choice, or grid interaction. */
  restoreSqlDraft = (sql: string): ViewOperationOutcome => {
    if (!this._state.initialViewResolved) return this._busy();
    if (this._recoveryRevision !== this._initialRecoveryRevision || this._attempt !== this._initialAttempt)
      return this._conflict();
    return this.setSqlDraft(sql);
  };

  setResultView = (resultView: ResultView, expectedRevision?: number): ViewOperationOutcome => {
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
    const previous = new Map(this._state.columns.map((column) => [column.column, column]));
    const layout = columns.map((column) => {
      const prior = previous.get(column.column);
      // A flex width follows the viewport. A user resize clears flex and records its width.
      return prior && (column.flex ?? 0) > 0 && (prior.flex ?? 0) > 0 ? { ...column, width: prior.width } : column;
    });
    if (!_.isEqual(layout, this._state.columns)) this._commit({ columns: structuredClone(layout) });
  };

  observePosition = (position: ReaderPosition, generation: number, resultId: string) => {
    if (!this._observing(generation, resultId)) return;
    try {
      validateReaderPosition(position);
    } catch {
      return;
    }
    if (_.isEqual(position, this._state.position)) return;
    this._recoveryRevision += 1;
    this._publish({ position: structuredClone(position) });
  };

  observeJsonPosition = (position: JsonPosition, generation: number, resultId: string, grid: ResultViewState) => {
    if (
      this._exclusive() ||
      this._state.resultView !== "json" ||
      generation !== this._state.jsonGeneration ||
      resultId !== this._state.queryResult?.resultId ||
      !_.isEqual(grid, this._state.grid)
    )
      return;
    try {
      validateJsonPosition(position);
    } catch {
      return;
    }
    if (_.isEqual(position, this._state.jsonPosition)) return;
    this._recoveryRevision += 1;
    this._publish({ jsonPosition: structuredClone(position) });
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

  importDataset = async (selection: WorkbookSelection, signal?: AbortSignal): Promise<ViewOperationOutcome> => {
    if (this._exclusive()) return this._busy();
    if (!this._api.workbook) return { status: "error", message: "Workbook selection is unavailable." };
    if (signal?.aborted) return { status: "cancelled" };
    try {
      selection = structuredClone(selection);
      validateWorkbookSelection(selection);
    } catch (error) {
      return { status: "error", message: _errorMessage(error) };
    }
    const request = this._begin("select");
    // A picker can close while its API ignores abort. Clear the operation now and reject any late response.
    const abort = () => {
      if (this._current(request)) this._cancel();
    };
    signal?.addEventListener("abort", abort, { once: true });
    if (signal?.aborted) abort();
    try {
      if (!this._current(request)) return { status: "cancelled" };
      const dataset = await this._api.workbook.select(selection, request.controller.signal);
      if (!this._current(request)) return { status: "cancelled" };
      this._acceptDataset(dataset, selection);
      return this._success();
    } catch (error) {
      return this._current(request) ? { status: "error", message: _errorMessage(error) } : { status: "cancelled" };
    } finally {
      signal?.removeEventListener("abort", abort);
      this._finish(request);
    }
  };

  /** Abort requests when this viewer session is unmounted. */
  disconnect = () => {
    const initial = this._attempt === this._initialAttempt;
    this._cancel();
    // Effect replay may reconnect this controller; only startup requests may restart.
    if (initial) this._initialAttempt = this._attempt;
  };

  /** Recover a file result unless a newer user operation has started. */
  recoverFileQuery = async (recovery: QueryRecovery = {}, signal?: AbortSignal): Promise<ViewOperationOutcome> => {
    const { sql, settings, position, jsonPosition, resultView } = recovery;
    if (this._attempt !== this._initialAttempt) return this._conflict();
    if (this._state.startupError) return { status: "error", message: this._state.startupError };
    if (resultView !== undefined && resultView !== "table" && resultView !== "json")
      return { status: "error", message: "Invalid result view." };
    try {
      if (settings) validateResultSettings(settings);
      if (position) validateReaderPosition(position);
      if (jsonPosition != null) validateJsonPosition(jsonPosition);
    } catch (error) {
      return { status: "error", message: _errorMessage(error) };
    }
    if (resultView !== undefined && resultView !== this._state.resultView) this._publish({ resultView });
    if (
      this._state.queryResult &&
      (sql === undefined || sql === this._state.queryResult.sql) &&
      (!settings || _.isEqual(settings.grid, this._state.grid))
    ) {
      if (
        settings &&
        !_.isEqual(reconcileColumnLayout(settings.columns, this._state.queryResult.firstBlock), this._state.columns)
      )
        this.setColumnLayout(settings.columns);
      if (position && !_.isEqual(position, this._state.position))
        this._publish({ position: structuredClone(position), gridGeneration: this._state.gridGeneration + 1 });
      if (jsonPosition !== undefined && !_.isEqual(jsonPosition, this._state.jsonPosition))
        this._publish({ jsonPosition: structuredClone(jsonPosition), jsonGeneration: this._state.jsonGeneration + 1 });
      return this._success();
    }
    return this.loadInitialQuery(recovery, signal);
  };

  loadInitialQuery = async (recovery: QueryRecovery = {}, signal?: AbortSignal): Promise<ViewOperationOutcome> => {
    if (this._exclusive()) return this._busy();
    const pending = this._executeQuery(recovery.sql ?? DEFAULT_SQL, signal, recovery);
    const attempt = this._attempt;
    this._initialAttempt = attempt;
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
    if (this._state.viewNotice !== null) this._publish({ viewNotice: null });
    return this._executeQuery(sql, signal);
  };

  applyView = async (
    definition: SavedViewDefinition,
    expectedRevision?: number,
    activeView: SavedView | null = null,
  ): Promise<ViewOperationOutcome> => {
    if (!this._matches(expectedRevision)) return this._conflict();
    if (this._exclusive()) return this._busy();
    try {
      definition = structuredClone(definition);
      activeView = structuredClone(activeView);
      validateDefinition(definition);
      if (activeView && !_.isEqual(activeView.definition, definition))
        throw new Error("Saved view does not match its definition.");
    } catch (error) {
      return { status: "error", message: _errorMessage(error) };
    }
    if (definition.source.file_id !== this._state.fileId) {
      return { status: "error", message: "This saved view belongs to a different file." };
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
        activeView,
        viewNotice: null,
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
  private async _executeQuery(
    sql: string,
    signal?: AbortSignal,
    recovery?: QueryRecovery,
  ): Promise<ViewOperationOutcome> {
    if (this._exclusive()) return this._busy();
    let settings = recovery?.settings;
    let position = recovery?.position;
    let jsonPosition = recovery?.jsonPosition;
    try {
      validateSql(sql);
      if (settings) {
        settings = structuredClone(settings);
        validateResultSettings(settings);
      }
      if (position) {
        position = structuredClone(position);
        validateReaderPosition(position);
      }
      if (jsonPosition != null) {
        jsonPosition = structuredClone(jsonPosition);
        validateJsonPosition(jsonPosition);
      }
    } catch (error) {
      return { status: "error", message: _errorMessage(error) };
    }
    const { dataset, grid, columns, position: previousPosition, jsonPosition: previousJsonPosition } = this._state;
    const request = this._begin("run");
    const abort = () => request.controller.abort();
    signal?.addEventListener("abort", abort, { once: true });
    if (signal?.aborted) abort();
    try {
      const startRow = position ? Math.floor(position.row / INITIAL_ROW_BLOCK_SIZE) * INITIAL_ROW_BLOCK_SIZE : 0;
      let response = await this._api.fetchRun(
        {
          sql,
          datasetId: dataset?.dataset_id,
          ...(settings ? { state: settings.grid } : {}),
          ...(startRow ? { startRow } : {}),
        },
        request.controller.signal,
      );
      if (!this._current(request)) return { status: "cancelled" };
      if (position && response.block.end_of_result) {
        if (response.block.rows.length === 0 && startRow > 0) {
          const block = await this._api.fetchRows(
            {
              result_id: response.result_id,
              start_row: 0,
              end_row: INITIAL_ROW_BLOCK_SIZE,
              ...(settings?.grid ?? EMPTY_GRID),
            },
            request.controller.signal,
          );
          response = { ...response, block };
          position = { ...position, row: 0 };
        } else {
          position = {
            ...position,
            row: Math.min(position.row, Math.max(0, response.block.start_row + response.block.rows.length - 1)),
          };
        }
      }
      if (!this._current(request)) return { status: "cancelled" };
      if (recovery && (grid !== this._state.grid || columns !== this._state.columns)) return { status: "cancelled" };
      if (recovery && previousPosition !== this._state.position && this._state.queryResult)
        return { status: "cancelled" };
      if (recovery && previousJsonPosition !== this._state.jsonPosition && this._state.queryResult)
        return { status: "cancelled" };
      if (settings) validateGridState(settings.grid, response.block);
      this._accept(response, sql, dataset, settings?.grid ?? EMPTY_GRID, settings?.columns ?? this._state.columns, {
        ...(position ? { position: previousPosition === this._state.position ? position : this._state.position } : {}),
        ...(recovery
          ? {
              jsonPosition:
                previousJsonPosition === this._state.jsonPosition ? (jsonPosition ?? null) : this._state.jsonPosition,
            }
          : {}),
      });
      return this._success();
    } catch (error) {
      return this._current(request) ? { status: "error", message: _errorMessage(error) } : { status: "cancelled" };
    } finally {
      signal?.removeEventListener("abort", abort);
      this._finish(request);
    }
  }
  private _busy(): ViewOperationOutcome {
    return { status: "error", message: "Wait for the current view operation to finish." };
  }
  private _exclusive() {
    return this._state.operation !== null && this._state.operation !== "run";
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
  private _begin(operation: NonNullable<ViewerSnapshot["operation"]>) {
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
      position: this._state.position ? { ...this._state.position, row: 0, column: null } : null,
      jsonPosition: null,
      startupError: null,
      gridGeneration: this._state.gridGeneration + 1,
      jsonGeneration: this._state.jsonGeneration + 1,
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
      position: null,
      jsonPosition: null,
      firstBlockState: EMPTY_GRID,
      choosingDataset: false,
      startupError: null,
      activeView: null,
    });
  }
  private async _changeRecord(
    operation: "save" | "share" | "copy" | "delete",
    change: () => Promise<SavedView | null>,
  ): Promise<ViewOperationOutcome> {
    if (this._state.operation !== null) return this._busy();
    const request = this._begin(operation);
    try {
      const activeView = await change();
      if (!this._current(request)) return { status: "cancelled" };
      if (operation === "share" && activeView && !this._definitionMatches(activeView.definition)) {
        const definition = structuredClone(activeView.definition);
        validateDefinition(definition);
        const response = await this._api.fetchApply(definition, request.controller.signal);
        if (!this._current(request)) return { status: "cancelled" };
        this._accept(response, definition.sql, response.dataset, definition.grid, definition.columns, {
          sqlDraft: definition.sql,
          selection: definition.source.workbook,
          resultView: definition.result_view,
          activeView: structuredClone(activeView),
          choosingDataset: false,
        });
      }
      this._commit({ activeView: structuredClone(activeView), viewNotice: activeView?.reply_warning ?? null });
      return this._success();
    } catch (error) {
      return this._current(request) ? { status: "error", message: _errorMessage(error) } : { status: "cancelled" };
    } finally {
      this._finish(request);
    }
  }
  private _commit(next: Partial<ViewerSnapshot>) {
    const revision = this._state.revision + 1;
    if (next.queryResult === undefined && next.grid !== undefined && !_.isEqual(next.grid, this._state.grid))
      next = {
        ...next,
        position: this._state.position ? { ...this._state.position, row: 0 } : null,
        jsonPosition: null,
        jsonGeneration: this._state.jsonGeneration + 1,
      };
    // Successful background queries may update settings without a new user interaction.
    if (
      (next.sqlDraft !== undefined && next.sqlDraft !== this._state.sqlDraft) ||
      (next.activeView !== undefined && next.activeView !== this._state.activeView) ||
      (next.queryResult === undefined && next.resultView !== undefined && next.resultView !== this._state.resultView) ||
      (next.queryResult === undefined &&
        ((next.grid !== undefined && !_.isEqual(next.grid, this._state.grid)) ||
          (next.columns !== undefined && !_.isEqual(next.columns, this._state.columns))))
    )
      this._recoveryRevision += 1;
    this._publish({ ...next, revision });
  }
  private _definitionMatches(definition: SavedViewDefinition): boolean {
    const saved = structuredClone(definition);
    saved.columns = reconcileColumnLayout(saved.columns, this._state.queryResult?.firstBlock ?? { columns: [] });
    const current = this.getDefinition();
    if (current) {
      // Match file-source and workbook defaults added by the API when saving.
      for (const candidate of [saved, current]) {
        candidate.source.kind ??= "file";
        if (candidate.source.workbook) {
          candidate.source.workbook.table_name ??= null;
          candidate.source.workbook.rectangle ??= null;
        }
      }
      // Flex widths follow the viewport rather than a saved column resize.
      for (const columns of [saved.columns, current.columns])
        for (const column of columns) if (column.flex !== null && column.flex > 0) column.width = 0;
    }
    return _.isEqual(saved, current);
  }
  private _publish(next: Partial<ViewerSnapshot>) {
    this._state = { ...this._state, ...next };
    for (const listener of this._listeners) listener();
  }
}

function _errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Could not update the view.";
}

export { DEFAULT_SQL, type ViewerSnapshot, ViewerController };
