import type { CellValue, ResultSchema } from "../api/contracts";

export type CellRectangle = { top: number; left: number; bottom: number; right: number };
export type WorkbookTable = {
  name: string;
  rectangle: CellRectangle;
  columns: string[];
  header_rows: number;
  totals_rows: number;
};
export type WorkbookSheet = { sheet_id: string; name: string; hidden: boolean; tables: WorkbookTable[] };
export type WorkbookCatalog = { sheets: WorkbookSheet[]; notice: string };
export type WorkbookPreviewRequest = { sheet_id: string; top: number; left: number; rows: number; columns: number };
export type WorkbookPreviewCell = {
  value: CellValue;
  formula: boolean;
  missing_cache: boolean;
  error: boolean;
  truncated: boolean;
};
export type WorkbookPreview = { rectangle: CellRectangle; rows: WorkbookPreviewCell[][]; merges: CellRectangle[] };
export type WorkbookSelection = {
  sheet_id: string;
  table_name?: string | null;
  rectangle?: CellRectangle | null;
  has_headers: boolean;
};
export type WorkbookInspection = ResultSchema & {
  sheet_name: string;
  rectangle: CellRectangle;
  row_count: number;
  warnings: string[];
};
export type WorkbookDataset = WorkbookInspection & { dataset_id: string };
export type WorkbookApi = {
  catalog: (signal?: AbortSignal) => Promise<WorkbookCatalog>;
  preview: (request: WorkbookPreviewRequest, signal?: AbortSignal) => Promise<WorkbookPreview>;
  inspect: (request: WorkbookSelection, signal?: AbortSignal) => Promise<WorkbookInspection>;
  select: (request: WorkbookSelection, signal?: AbortSignal) => Promise<WorkbookDataset>;
};
