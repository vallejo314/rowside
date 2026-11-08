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

/** Start a new picker session when the workbook API identity changes. */
function WorkbookPicker(props: PickerProps) {
  const [session, setSession] = useState({ api: props.api, revision: 0 });
  if (session.api !== props.api) setSession({ api: props.api, revision: session.revision + 1 });
  return <WorkbookPickerSession key={session.revision} {...props} />;
}

/**
 * Inspect a Table or range before importing it.
 *
 * The reducer owns drafts and inspection validity. The session owns requests
 * and navigation; the caller publishes the imported dataset.
 */
function WorkbookPickerSession({ api, onSelect, onCancel }: PickerProps) {
  const [catalog, setCatalog] = useState<WorkbookCatalog | null>(null);
  const [catalogError, setCatalogError] = useState<string | null>(null);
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
  const [preview, setPreview] = useState<{ key: string; result: WorkbookPreview } | null>(null);
  const [previewError, setPreviewError] = useState<{ key: string; message: string } | null>(null);
  const [previewAttempt, setPreviewAttempt] = useState(0);
  const [busy, setBusy] = useState<"inspect" | "select" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const operation = useRef<AbortController | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    heading.current?.focus();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void Promise.resolve()
      .then(async () => {
        if (controller.signal.aborted) return;
        const next = await api.catalog(controller.signal);
        if (controller.signal.aborted) return;
        setCatalog(next);
        setCatalogError(null);
        const first = next.sheets.find((sheet) => !sheet.hidden);
        dispatchSelection({ type: "sheet", sheet: first ?? null });
        const table = first?.tables[0];
        setWindowStart(table ? { top: table.rectangle.top, left: table.rectangle.left } : { top: 1, left: 1 });
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) setCatalogError(_message(failure));
      });
    return () => controller.abort();
  }, [api, catalogAttempt]);

  const windowKey = JSON.stringify([sheetId, windowStart, previewAttempt]);
  useEffect(() => {
    if (!sheetId) return;
    const controller = new AbortController();
    void Promise.resolve()
      .then(async () => {
        if (controller.signal.aborted) return;
        const result = await api.preview(
          { sheet_id: sheetId, ...windowStart, rows: 50, columns: 20 },
          controller.signal,
        );
        if (!controller.signal.aborted) {
          setPreview({ key: windowKey, result });
          setPreviewError(null);
        }
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) setPreviewError({ key: windowKey, message: _message(failure) });
      });
    return () => controller.abort();
  }, [api, sheetId, windowStart, windowKey]);
  useEffect(
    () => () => {
      operation.current?.abort();
      operation.current = null;
    },
    [],
  );

  const currentPreview = preview?.key === windowKey ? preview.result : null;
  const currentPreviewError = previewError?.key === windowKey ? previewError.message : null;

  /** Route user edits through the reducer and clear errors from the previous selection. */
  function changeSelection(action: WorkbookSelectionAction) {
    if (operation.current) return false;
    dispatchSelection(action);
    setError(null);
    return true;
  }

  function selectRectangle(next: CellRectangle) {
    changeSelection({ type: "rectangle", rectangle: next });
  }

  async function inspectSelection() {
    if (!selection || operation.current) return;
    const controller = new AbortController();
    operation.current = controller;
    setBusy("inspect");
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
      if (!controller.signal.aborted && operation.current === controller) setError(_message(failure));
    } finally {
      if (operation.current === controller) {
        operation.current = null;
        if (!controller.signal.aborted) setBusy(null);
      }
    }
  }

  async function confirmSelection() {
    if (!selection || !currentInspection || operation.current) return;
    const controller = new AbortController();
    operation.current = controller;
    setBusy("select");
    setError(null);
    try {
      const result = await api.select(selection, controller.signal);
      if (!controller.signal.aborted && operation.current === controller) onSelect?.(result, selection);
    } catch (failure) {
      if (!controller.signal.aborted && operation.current === controller) setError(_message(failure));
    } finally {
      if (operation.current === controller) {
        operation.current = null;
        if (!controller.signal.aborted) setBusy(null);
      }
    }
  }

  function jumpToCell() {
    if (operation.current) return;
    const cell = parseRange(jumpText);
    if (!cell || cell.top !== cell.bottom || cell.left !== cell.right) {
      setError("Enter one cell such as B14 to move the preview.");
      return;
    }
    setError(null);
    setWindowStart((current) =>
      current.top === cell.top && current.left === cell.left ? current : { top: cell.top, left: cell.left },
    );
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
                  if (!changeSelection({ type: "sheet", sheet: next ?? null })) return;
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
                  if (!changeSelection({ type: "table", name: next?.name ?? "" })) return;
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

function _message(error: unknown): string {
  return error instanceof Error ? error.message : "Could not read the workbook.";
}

export { WorkbookPicker };
