import { useEffect, useReducer, useRef, useState } from "react";
import { Button, Checkbox, NativeSelect, TextInput } from "@mantine/core";
import type {
  CellRectangle,
  WorkbookApi,
  WorkbookCatalog,
  WorkbookDataset,
  WorkbookPreview,
  WorkbookSelection,
} from "./contracts";
import { MAX_SHEET_COLUMNS, MAX_SHEET_ROWS, parseRange, rangeAddress } from "./ranges";
import { WorkbookGrid } from "./WorkbookGrid";
import {
  createWorkbookSelectionState,
  resolveWorkbookSelection,
  workbookSelectionReducer,
  type WorkbookSelectionAction,
} from "./workbookSelection";
import "./workbook.css";

type PickerProps = {
  api: WorkbookApi;
  onSelect?: (dataset: WorkbookDataset, selection: WorkbookSelection) => void;
  onCancel?: () => void;
};

/**
 * Inspect a native Table or custom range before importing it. The selection reducer
 * owns drafts and inspection validity. This component owns request cancellation,
 * preview navigation, and errors. The caller owns dataset publication after Select.
 */
function WorkbookPicker({ api, onSelect, onCancel }: PickerProps) {
  const [catalogResponse, setCatalog] = useState<{ api: WorkbookApi; result: WorkbookCatalog } | null>(null);
  const catalog = catalogResponse?.api === api ? catalogResponse.result : null;
  const [catalogFailure, setCatalogError] = useState<{ api: WorkbookApi; message: string } | null>(null);
  const catalogError = catalogFailure?.api === api ? catalogFailure.message : null;
  const [catalogAttempt, setCatalogAttempt] = useState(0);
  const [selectionState, dispatchSelection] = useReducer(
    workbookSelectionReducer,
    undefined,
    createWorkbookSelectionState,
  );
  const { sheet, tableName, rangeText, hasHeaders, inspection: currentInspection } = selectionState;
  const sheetId = catalog ? (sheet?.sheet_id ?? "") : "";
  const { table, rectangle, selection: resolvedSelection, selectionKey } = resolveWorkbookSelection(selectionState);
  const selection = catalog ? resolvedSelection : null;
  const [showHidden, setShowHidden] = useState(false);
  const [windowStart, setWindowStart] = useState({ top: 1, left: 1 });
  const [jumpText, setJumpText] = useState("A1");
  const [preview, setPreview] = useState<{ api: WorkbookApi; key: string; result: WorkbookPreview } | null>(null);
  const [previewError, setPreviewError] = useState<{ api: WorkbookApi; key: string; message: string } | null>(null);
  const [previewAttempt, setPreviewAttempt] = useState(0);
  const [pendingOperation, setBusy] = useState<{ api: WorkbookApi; kind: "inspect" | "select" } | null>(null);
  const busy = pendingOperation?.api === api ? pendingOperation.kind : null;
  const [operationFailure, setError] = useState<{ api: WorkbookApi; message: string } | null>(null);
  const error = operationFailure?.api === api ? operationFailure.message : null;
  const operation = useRef<AbortController | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    heading.current?.focus();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void api
      .catalog(controller.signal)
      .then((next) => {
        if (controller.signal.aborted) return;
        setCatalog({ api, result: next });
        setCatalogError(null);
        const first = next.sheets.find((sheet) => !sheet.hidden);
        dispatchSelection({ type: "sheet", sheet: first ?? null });
        const table = first?.tables[0];
        setWindowStart(table ? { top: table.rectangle.top, left: table.rectangle.left } : { top: 1, left: 1 });
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) setCatalogError({ api, message: message(failure) });
      });
    return () => controller.abort();
  }, [api, catalogAttempt]);

  const windowKey = JSON.stringify([sheetId, windowStart, previewAttempt]);
  useEffect(() => {
    if (!sheetId) return;
    const controller = new AbortController();
    void api
      .preview({ sheet_id: sheetId, ...windowStart, rows: 50, columns: 20 }, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) {
          setPreview({ api, key: windowKey, result });
          setPreviewError(null);
        }
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) setPreviewError({ api, key: windowKey, message: message(failure) });
      });
    return () => controller.abort();
  }, [api, sheetId, windowStart, windowKey]);
  useEffect(() => () => operation.current?.abort(), [api]);

  const currentPreview = preview?.api === api && preview.key === windowKey ? preview.result : null;
  const currentPreviewError = previewError?.api === api && previewError.key === windowKey ? previewError.message : null;

  /** Route user edits through the reducer and clear errors from the previous selection. */
  function changeSelection(action: WorkbookSelectionAction) {
    if (busy) return;
    operation.current?.abort();
    dispatchSelection(action);
    setError(null);
  }

  function selectRectangle(next: CellRectangle) {
    changeSelection({ type: "rectangle", rectangle: next });
  }

  async function inspectSelection() {
    if (!selection || busy) return;
    const controller = new AbortController();
    operation.current = controller;
    setBusy({ api, kind: "inspect" });
    setError(null);
    dispatchSelection({ type: "inspectionStarted" });
    try {
      const result = await api.inspect(selection, controller.signal);
      if (!controller.signal.aborted && operation.current === controller) {
        dispatchSelection({ type: "inspectionReceived", selectionKey, result });
        if (rectangle)
          setWindowStart((current) =>
            current.top === rectangle.top && current.left === rectangle.left
              ? current
              : { top: rectangle.top, left: rectangle.left },
          );
      }
    } catch (failure) {
      if (!controller.signal.aborted && operation.current === controller) setError({ api, message: message(failure) });
    } finally {
      if (operation.current === controller) {
        operation.current = null;
        if (!controller.signal.aborted) setBusy(null);
      }
    }
  }

  async function confirmSelection() {
    if (!selection || !currentInspection || busy) return;
    const controller = new AbortController();
    operation.current = controller;
    setBusy({ api, kind: "select" });
    setError(null);
    try {
      const result = await api.select(selection, controller.signal);
      if (!controller.signal.aborted && operation.current === controller) onSelect?.(result, selection);
    } catch (failure) {
      if (!controller.signal.aborted && operation.current === controller) setError({ api, message: message(failure) });
    } finally {
      if (operation.current === controller) {
        operation.current = null;
        if (!controller.signal.aborted) setBusy(null);
      }
    }
  }

  function jumpToCell() {
    const cell = parseRange(jumpText);
    if (!cell || cell.top !== cell.bottom || cell.left !== cell.right) {
      setError({ api, message: "Enter one cell such as B14 to move the preview." });
      return;
    }
    setError(null);
    setWindowStart({ top: cell.top, left: cell.left });
  }

  return (
    <section className="workbook-picker" aria-label="Choose workbook data">
      <div className="workbook-heading">
        <h2 ref={heading} tabIndex={-1}>
          Choose a Table or Cell Range
        </h2>
        <p className="workbook-notice">
          {catalog?.notice ?? "Uses saved formula results. Recalculate and save the workbook before uploading."}
        </p>
      </div>
      {catalogError && (
        <p className="viewer__error" role="alert">
          {catalogError}{" "}
          <Button
            variant="subtle"
            size="xs"
            onClick={() => {
              setCatalogError(null);
              setCatalogAttempt((value) => value + 1);
            }}
          >
            Retry Workbook
          </Button>
        </p>
      )}
      {!catalog && !catalogError && <p role="status">Reading workbook…</p>}
      {!catalog && onCancel && (
        <Button variant="subtle" size="xs" onClick={onCancel}>
          Cancel
        </Button>
      )}
      {catalog && (
        <>
          <fieldset className="workbook-controls" disabled={busy !== null}>
            <label>
              Worksheet
              <NativeSelect
                value={sheetId}
                onChange={(event) => {
                  const next = catalog.sheets.find((candidate) => candidate.sheet_id === event.target.value);
                  const firstTable = next?.tables[0];
                  changeSelection({ type: "sheet", sheet: next ?? null });
                  setWindowStart(
                    firstTable
                      ? { top: firstTable.rectangle.top, left: firstTable.rectangle.left }
                      : { top: 1, left: 1 },
                  );
                }}
              >
                {!sheetId && <option value="">Choose a Worksheet</option>}
                {catalog.sheets
                  .filter((candidate) => showHidden || !candidate.hidden || candidate.sheet_id === sheetId)
                  .map((candidate) => (
                    <option key={candidate.sheet_id} value={candidate.sheet_id}>
                      {candidate.name}
                      {candidate.hidden ? " (hidden)" : ""}
                    </option>
                  ))}
              </NativeSelect>
            </label>
            <label>
              Table or Range
              <NativeSelect
                value={tableName}
                onChange={(event) => {
                  const next = sheet?.tables.find((candidate) => candidate.name === event.target.value);
                  changeSelection({ type: "table", name: next?.name ?? "" });
                  if (next) {
                    setWindowStart({ top: next.rectangle.top, left: next.rectangle.left });
                  }
                }}
              >
                <option value="">Custom Range</option>
                {sheet?.tables.map((candidate) => (
                  <option key={candidate.name} value={candidate.name}>
                    {candidate.name} — {rangeAddress(candidate.rectangle)}
                  </option>
                ))}
              </NativeSelect>
            </label>
            <label>
              Cell Range
              <TextInput
                value={table ? rangeAddress(table.rectangle) : rangeText}
                disabled={Boolean(table)}
                spellCheck={false}
                onChange={(event) => {
                  changeSelection({ type: "range", text: event.target.value });
                }}
                placeholder="B4:G212"
              />
            </label>
            <Checkbox
              className="workbook-checkbox"
              label="First selected row contains headers"
              checked={table ? table.header_rows > 0 : hasHeaders}
              disabled={Boolean(table)}
              onChange={(event) => {
                changeSelection({ type: "headers", checked: event.target.checked });
              }}
            />
            <Checkbox
              className="workbook-checkbox"
              label="Show Hidden Worksheets"
              checked={showHidden}
              onChange={(event) => setShowHidden(event.target.checked)}
            />
          </fieldset>
          <p className="workbook-guidance">
            Drag across cells in the preview or enter an A1 range. The import includes every selected row and excludes
            native Table totals.
          </p>
          <div className="workbook-preview-toolbar">
            {currentPreview && (
              <p className="workbook-window">
                Showing {rangeAddress(currentPreview.rectangle)}
                {currentPreview.merges.length
                  ? ` · Merged cells: ${currentPreview.merges.map(rangeAddress).join(", ")}`
                  : ""}
              </p>
            )}
            <div className="workbook-navigation">
              <label>
                Jump to Cell
                <TextInput
                  value={jumpText}
                  disabled={Boolean(busy)}
                  onChange={(event) => setJumpText(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") jumpToCell();
                  }}
                />
              </label>
              <Button variant="light" size="xs" disabled={Boolean(busy)} onClick={jumpToCell}>
                Go
              </Button>
              <Button
                variant="subtle"
                size="xs"
                disabled={Boolean(busy) || windowStart.top === 1}
                onClick={() => setWindowStart((current) => ({ ...current, top: Math.max(1, current.top - 50) }))}
              >
                Previous Rows
              </Button>
              <Button
                variant="subtle"
                size="xs"
                disabled={Boolean(busy) || windowStart.top + 50 > MAX_SHEET_ROWS}
                onClick={() =>
                  setWindowStart((current) => ({ ...current, top: Math.min(MAX_SHEET_ROWS, current.top + 50) }))
                }
              >
                Next Rows
              </Button>
              <Button
                variant="subtle"
                size="xs"
                disabled={Boolean(busy) || windowStart.left === 1}
                onClick={() => setWindowStart((current) => ({ ...current, left: Math.max(1, current.left - 20) }))}
              >
                Previous Columns
              </Button>
              <Button
                variant="subtle"
                size="xs"
                disabled={Boolean(busy) || windowStart.left + 20 > MAX_SHEET_COLUMNS}
                onClick={() =>
                  setWindowStart((current) => ({ ...current, left: Math.min(MAX_SHEET_COLUMNS, current.left + 20) }))
                }
              >
                Next Columns
              </Button>
            </div>
          </div>
          {sheetId && !currentPreview && !currentPreviewError && <p role="status">Loading cells…</p>}
          {currentPreviewError && (
            <p className="viewer__error" role="alert">
              {currentPreviewError}{" "}
              <Button
                variant="subtle"
                size="xs"
                disabled={Boolean(busy)}
                onClick={() => setPreviewAttempt((value) => value + 1)}
              >
                Retry Preview
              </Button>
            </p>
          )}
          {currentPreview && (
            <WorkbookGrid
              preview={currentPreview}
              selectedRectangle={rectangle}
              onSelect={selectRectangle}
              disabled={Boolean(busy)}
            />
          )}
          {!rectangle && (
            <p className="viewer__error" role="alert">
              Enter a valid rectangle such as B4:G212.
            </p>
          )}
          {currentInspection && (
            <section className="workbook-inspection" aria-label="Selection column names and types">
              <p>
                <strong>
                  {currentInspection.sheet_name}!{rangeAddress(currentInspection.rectangle)}
                </strong>{" "}
                · {currentInspection.row_count.toLocaleString()} data rows · {currentInspection.columns.length} columns
              </p>
              <div className="workbook-columns">
                {currentInspection.columns.map((column) => (
                  <span key={column.name}>
                    <strong>{column.name}</strong> <code>{column.data_type}</code>
                  </span>
                ))}
              </div>
              {currentInspection.warnings.slice(1).map((warning) => (
                <p key={warning}>{warning}</p>
              ))}
            </section>
          )}
          {error && (
            <p className="viewer__error" role="alert">
              {error}
            </p>
          )}
          <div className="workbook-actions">
            {onCancel && (
              <Button
                variant="subtle"
                size="xs"
                onClick={() => {
                  operation.current?.abort();
                  operation.current = null;
                  setBusy(null);
                  onCancel();
                }}
              >
                Cancel
              </Button>
            )}
            <div className="workbook-selection-actions">
              <Button
                variant="light"
                size="xs"
                disabled={!selection || Boolean(busy)}
                onClick={() => void inspectSelection()}
              >
                {busy === "inspect" ? "Inspecting Selection…" : "Preview Selection"}
              </Button>
              <svg
                className="workbook-selection-arrow"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.75"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
                focusable="false"
              >
                <path d="M4 12h16m-6-6 6 6-6 6" />
              </svg>
              <Button size="xs" disabled={!currentInspection || Boolean(busy)} onClick={() => void confirmSelection()}>
                {busy === "select" ? "Importing Selection…" : "Use Selection"}
              </Button>
            </div>
          </div>
        </>
      )}
    </section>
  );
}

function message(error: unknown): string {
  return error instanceof Error ? error.message : "Could not read the workbook.";
}

export { WorkbookPicker };
