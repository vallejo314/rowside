import { useEffect, useMemo, useRef, useState } from "react";
import { Button, Checkbox, NativeSelect, TextInput } from "@mantine/core";
import type {
  CellRectangle,
  WorkbookApi,
  WorkbookCatalog,
  WorkbookDataset,
  WorkbookInspection,
  WorkbookPreview,
  WorkbookSelection,
} from "./contracts";
import { MAX_SHEET_COLUMNS, MAX_SHEET_ROWS, parseRange, rangeAddress } from "./ranges";
import { WorkbookGrid } from "./WorkbookGrid";
import "./workbook.css";

type PickerProps = {
  api: WorkbookApi;
  onSelect?: (dataset: WorkbookDataset, selection: WorkbookSelection) => void;
  onCancel?: () => void;
};

/** Discover native Tables or inspect a custom rectangle before committing it. */
function WorkbookPicker({ api, onSelect, onCancel }: PickerProps) {
  const [catalog, setCatalog] = useState<WorkbookCatalog | null>(null);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [catalogAttempt, setCatalogAttempt] = useState(0);
  const [sheetId, setSheetId] = useState("");
  const [showHidden, setShowHidden] = useState(false);
  const [tableName, setTableName] = useState("");
  const [rangeText, setRangeText] = useState("A1:D20");
  const [hasHeaders, setHasHeaders] = useState(true);
  const [windowStart, setWindowStart] = useState({ top: 1, left: 1 });
  const [jumpText, setJumpText] = useState("A1");
  const [preview, setPreview] = useState<{ key: string; result: WorkbookPreview } | null>(null);
  const [previewError, setPreviewError] = useState<{ key: string; message: string } | null>(null);
  const [previewAttempt, setPreviewAttempt] = useState(0);
  const [inspection, setInspection] = useState<{ key: string; result: WorkbookInspection } | null>(null);
  const [busy, setBusy] = useState<"inspect" | "select" | null>(null);
  const [error, setError] = useState<string | null>(null);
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
        setCatalog(next);
        setCatalogError(null);
        const first = next.sheets.find((sheet) => !sheet.hidden);
        setSheetId(first?.sheet_id ?? "");
        const table = first?.tables[0];
        setTableName(table?.name ?? "");
        if (table) {
          setRangeText(rangeAddress(table.rectangle));
          setWindowStart({ top: table.rectangle.top, left: table.rectangle.left });
        }
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) setCatalogError(message(failure));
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
          setPreview({ key: windowKey, result });
          setPreviewError(null);
        }
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) setPreviewError({ key: windowKey, message: message(failure) });
      });
    return () => controller.abort();
  }, [api, sheetId, windowStart, windowKey]);
  useEffect(() => () => operation.current?.abort(), []);

  const sheet = catalog?.sheets.find((candidate) => candidate.sheet_id === sheetId);
  const table = sheet?.tables.find((candidate) => candidate.name === tableName);
  const rectangle = table?.rectangle ?? parseRange(rangeText);
  const selection = useMemo<WorkbookSelection | null>(() => {
    if (!sheetId) return null;
    if (tableName) return { sheet_id: sheetId, table_name: tableName, has_headers: true };
    const range = parseRange(rangeText);
    return range ? { sheet_id: sheetId, rectangle: range, has_headers: hasHeaders } : null;
  }, [sheetId, tableName, rangeText, hasHeaders]);
  const selectionKey = JSON.stringify(selection);
  const currentInspection = inspection?.key === selectionKey ? inspection.result : null;
  const currentPreview = preview?.key === windowKey ? preview.result : null;
  const currentPreviewError = previewError?.key === windowKey ? previewError.message : null;

  function selectRectangle(next: CellRectangle) {
    if (busy) return;
    setTableName("");
    setRangeText(rangeAddress(next));
    setInspection(null);
    setError(null);
  }

  async function inspectSelection() {
    if (!selection || busy) return;
    const controller = new AbortController();
    operation.current = controller;
    setBusy("inspect");
    setError(null);
    setInspection(null);
    try {
      const result = await api.inspect(selection, controller.signal);
      if (!controller.signal.aborted) {
        setInspection({ key: selectionKey, result });
        if (rectangle)
          setWindowStart((current) =>
            current.top === rectangle.top && current.left === rectangle.left
              ? current
              : { top: rectangle.top, left: rectangle.left },
          );
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(message(failure));
    } finally {
      if (!controller.signal.aborted) setBusy(null);
    }
  }

  async function confirmSelection() {
    if (!selection || !currentInspection || busy) return;
    const controller = new AbortController();
    operation.current = controller;
    setBusy("select");
    setError(null);
    try {
      const result = await api.select(selection, controller.signal);
      if (!controller.signal.aborted) onSelect?.(result, selection);
    } catch (failure) {
      if (!controller.signal.aborted) setError(message(failure));
    } finally {
      if (!controller.signal.aborted) setBusy(null);
    }
  }

  function jumpToCell() {
    const cell = parseRange(jumpText);
    if (!cell || cell.top !== cell.bottom || cell.left !== cell.right) {
      setError("Enter one cell such as B14 to move the preview.");
      return;
    }
    setError(null);
    setWindowStart({ top: cell.top, left: cell.left });
  }

  return (
    <section className="workbook-picker" aria-label="Choose workbook data">
      <h2 ref={heading} tabIndex={-1}>
        Choose a Table or Cell Range
      </h2>
      <p className="workbook-notice">
        {catalog?.notice ?? "Uses saved formula results. Recalculate and save the workbook before uploading."}
      </p>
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
                  setSheetId(next?.sheet_id ?? "");
                  setTableName(firstTable?.name ?? "");
                  setInspection(null);
                  setError(null);
                  setRangeText(firstTable ? rangeAddress(firstTable.rectangle) : "A1:D20");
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
                  setTableName(next?.name ?? "");
                  setInspection(null);
                  setError(null);
                  if (next) {
                    setRangeText(rangeAddress(next.rectangle));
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
                  setRangeText(event.target.value);
                  setInspection(null);
                  setError(null);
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
                setHasHeaders(event.target.checked);
                setInspection(null);
              }}
            />
            <Checkbox
              className="workbook-checkbox"
              label="Show Hidden Worksheets"
              checked={showHidden}
              onChange={(event) => setShowHidden(event.target.checked)}
            />
          </fieldset>
          <p>
            Drag across the loaded cells or enter an A1 range. All rows in the selection are included; native Table
            totals are excluded.
          </p>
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
          {sheetId && !currentPreview && !currentPreviewError && <p role="status">Loading cells…</p>}
          {currentPreviewError && (
            <p className="viewer__error" role="alert">
              {currentPreviewError}{" "}
              <Button variant="subtle" size="xs" onClick={() => setPreviewAttempt((value) => value + 1)}>
                Retry Preview
              </Button>
            </p>
          )}
          {currentPreview && (
            <>
              <p className="workbook-window">
                Showing {rangeAddress(currentPreview.rectangle)}
                {currentPreview.merges.length
                  ? ` · Merged cells: ${currentPreview.merges.map(rangeAddress).join(", ")}`
                  : ""}
              </p>
              <WorkbookGrid preview={currentPreview} selectedRectangle={rectangle} onSelect={selectRectangle} />
            </>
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
              <Button variant="subtle" size="xs" disabled={Boolean(busy)} onClick={onCancel}>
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
