/** Workbook catalog, preview, selection, inspection, dataset, and API transport types. */

import type { CellValue, ResultSchema } from "../api/types";

type CellRectangle = { top: number; left: number; bottom: number; right: number };
type WorkbookTable = {
  name: string;
  rectangle: CellRectangle;
  columns: string[];
  header_rows: number;
  totals_rows: number;
};
type WorkbookSheet = { sheet_id: string; name: string; hidden: boolean; tables: WorkbookTable[] };
type WorkbookCatalog = { sheets: WorkbookSheet[]; notice: string };
type WorkbookPreviewRequest = { sheet_id: string; top: number; left: number; rows: number; columns: number };
type WorkbookPreviewCell = {
  value: CellValue;
  formula: boolean;
  missing_cache: boolean;
  error: boolean;
  truncated: boolean;
};
type WorkbookPreview = { rectangle: CellRectangle; rows: WorkbookPreviewCell[][]; merges: CellRectangle[] };
type WorkbookSelection = {
  sheet_id: string;
  has_headers: boolean;
} & ({ table_name: string; rectangle?: null } | { table_name?: null; rectangle: CellRectangle });
type WorkbookInspection = ResultSchema & {
  sheet_name: string;
  rectangle: CellRectangle;
  row_count: number;
  warnings: string[];
};
type WorkbookDataset = WorkbookInspection & { dataset_id: string };
type WorkbookApi = {
  catalog: (signal?: AbortSignal) => Promise<WorkbookCatalog>;
  preview: (request: WorkbookPreviewRequest, signal?: AbortSignal) => Promise<WorkbookPreview>;
  inspect: (request: WorkbookSelection, signal?: AbortSignal) => Promise<WorkbookInspection>;
  select: (request: WorkbookSelection, signal?: AbortSignal) => Promise<WorkbookDataset>;
};

const WORKBOOK_PREVIEW_ROWS = 50;
const WORKBOOK_PREVIEW_COLUMNS = 20;

export {
  WORKBOOK_PREVIEW_ROWS,
  WORKBOOK_PREVIEW_COLUMNS,
  type CellRectangle,
  type WorkbookTable,
  type WorkbookSheet,
  type WorkbookCatalog,
  type WorkbookPreviewRequest,
  type WorkbookPreviewCell,
  type WorkbookPreview,
  type WorkbookSelection,
  type WorkbookInspection,
  type WorkbookDataset,
  type WorkbookApi,
};
