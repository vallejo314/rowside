import type { WorkbookApi, WorkbookDataset } from "../workbook/contracts";
import type { SavedViewDefinition, ViewerStateApi } from "../viewer/contracts";

export type CellValue = string | number | boolean | null;

export type QueryRowBlock = {
  columns: Array<{ name: string; data_type: string }>;
  rows: CellValue[][];
  start_row: number;
  end_of_result: boolean;
};

export type QueryRow = Record<string, CellValue>;

export type QueryRowsRequest = {
  result_id: string;
  start_row: number;
  end_row: number;
  sorts: Array<{ column: string; direction: "asc" | "desc" }>;
  filters: Record<string, StringFilterModel>;
};

export type ResultViewState = Pick<QueryRowsRequest, "sorts" | "filters">;

export type QueryRunResponse = {
  result_id: string;
  block: QueryRowBlock;
};

export type FetchQueryRows = (request: QueryRowsRequest, signal?: AbortSignal) => Promise<QueryRowBlock>;

export type StringFilterModel =
  { kind: "text"; operator: "contains" | "equals"; value: string } | { kind: "values"; values: Array<string | null> };

export type ValueOptionsResult =
  { kind: "values"; values: Array<string | null> } | { kind: "too_many" } | { kind: "too_long" };

export type ResultSchema = {
  columns: Array<{ name: string; data_type: string }>;
};

export type DemoSourceInfo = {
  kind: "generated" | "slack_file";
  filename: string;
};

export type JsonResultPage = {
  records: string[];
  start_row: number;
  end_of_result: boolean;
};

export type FetchJsonPage = (request: QueryRowsRequest, signal?: AbortSignal) => Promise<JsonResultPage>;

export type HostedReader =
  | { format: "parquet" }
  | { format: "csv" }
  | { format: "json"; layout: "auto" | "newline_delimited" }
  | { format: "xlsx" };
export type HostedSourceInfo = { kind: "viewer_file"; filename: string; size_bytes: number; reader: HostedReader };
export type ViewerSourceInfo = DemoSourceInfo | HostedSourceInfo;

export type ViewerApi = {
  fetchSource: (signal?: AbortSignal) => Promise<ViewerSourceInfo>;
  fetchSchema: (signal?: AbortSignal, datasetId?: string) => Promise<ResultSchema>;
  fetchRun: (
    sql: string,
    signal?: AbortSignal,
    datasetId?: string,
    state?: ResultViewState,
  ) => Promise<QueryRunResponse>;
  state?: ViewerStateApi;
  fetchApply: (
    definition: SavedViewDefinition,
    signal?: AbortSignal,
  ) => Promise<QueryRunResponse & { dataset: WorkbookDataset | null }>;
  workbook?: WorkbookApi;
  fetchRows: (request: QueryRowsRequest, signal?: AbortSignal) => Promise<QueryRowBlock>;
  fetchJson: FetchJsonPage;
  fetchExport: (
    format: ExportFormat,
    resultId: string,
    state: ResultViewState,
    signal?: AbortSignal,
  ) => Promise<ExportLink>;
  fetchValues: (resultId: string, column: string) => Promise<ValueOptionsResult>;
};

export const EXPORT_FORMATS = [
  { value: "csv", label: "CSV" },
  { value: "parquet", label: "Parquet" },
  { value: "xlsx", label: "Excel (.xlsx)" },
] as const;
export type ExportFormat = (typeof EXPORT_FORMATS)[number]["value"];

export type ExportLink = { download_path: string; expires_in_seconds: number };

export const INITIAL_ROW_BLOCK_SIZE = 50;
