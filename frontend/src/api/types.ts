/**
 * Shared viewer HTTP request, response, filter, and export type definitions and constants.
 *
 * Defines `ViewerApi`, `ResultApi`, `EXPORT_FORMATS`, and row/value limits
 * aligned with the backend domain schemas.
 */

import type { WorkbookApi, WorkbookDataset } from "../workbook/types";
import type { SavedViewDefinition, ViewerStateApi } from "../viewer/types";

type CellValue = string | number | boolean | null;

type ResultSchema = {
  columns: Array<{ name: string; data_type: string }>;
};

type QueryRowBlock = ResultSchema & {
  rows: CellValue[][];
  start_row: number;
  end_of_result: boolean;
};

type QueryRow = Record<string, CellValue>;

type QueryRowsRequest = {
  result_id: string;
  start_row: number;
  end_row: number;
  sorts: Array<{ column: string; direction: "asc" | "desc" }>;
  filters: Record<string, StringFilterModel>;
};

type ResultViewState = Pick<QueryRowsRequest, "sorts" | "filters">;

type QueryRunResponse = {
  result_id: string;
  block: QueryRowBlock;
};

type QueryRunRequest = { sql: string; state?: ResultViewState; startRow?: number };
type FileQueryRunRequest = QueryRunRequest & { datasetId?: string };
type QueryRunBody = Omit<QueryRowsRequest, "result_id"> & { sql: string; dataset_id?: string };
type FileSchemaRequest = { datasetId?: string };
type ExportRequest = { format: ExportFormat; resultId: string; state: ResultViewState };
type FetchExport = (request: ExportRequest, signal?: AbortSignal) => Promise<ExportLink>;

type FetchQueryRows = (request: QueryRowsRequest, signal?: AbortSignal) => Promise<QueryRowBlock>;

type StringFilterModel =
  { kind: "text"; operator: "contains" | "equals"; value: string } | { kind: "values"; values: Array<string | null> };

type ValueOptionsResult =
  { kind: "values"; values: Array<string | null> } | { kind: "too_many" } | { kind: "too_long" };

type DemoSourceInfo = {
  kind: "generated" | "slack_file";
  filename: string;
};
type DemoThreadReply = { ts: string; text: string; viewer_path: string };

type JsonResultPage = {
  records: string[];
  start_row: number;
  end_of_result: boolean;
};

type FetchJsonPage = (request: QueryRowsRequest, signal?: AbortSignal) => Promise<JsonResultPage>;
type ValueOptionsRequest = { resultId: string; column: string };
type FetchValueOptions = (request: ValueOptionsRequest, signal?: AbortSignal) => Promise<ValueOptionsResult>;

type HostedReader =
  | { format: "parquet" }
  | { format: "csv" }
  | { format: "json"; layout: "auto" | "newline_delimited" }
  | { format: "xlsx" };
type HostedSourceInfo = { kind: "viewer_file"; filename: string; size_bytes: number; reader: HostedReader };
type ViewerSourceInfo = DemoSourceInfo | HostedSourceInfo;

type ResultApi = {
  fetchRows: FetchQueryRows;
  fetchJson: FetchJsonPage;
  fetchExport: FetchExport;
  fetchValues: FetchValueOptions;
};

type ViewerApi = ResultApi & {
  fetchSource: (signal?: AbortSignal) => Promise<ViewerSourceInfo>;
  fetchSchema: (request: FileSchemaRequest, signal?: AbortSignal) => Promise<ResultSchema>;
  fetchRun: (request: FileQueryRunRequest, signal?: AbortSignal) => Promise<QueryRunResponse>;
  state?: ViewerStateApi;
  fetchApply: (
    definition: SavedViewDefinition,
    signal?: AbortSignal,
  ) => Promise<QueryRunResponse & { dataset: WorkbookDataset | null }>;
  workbook?: WorkbookApi;
};

type ExportFormat = (typeof EXPORT_FORMATS)[number]["value"];

type ExportLink = { download_path: string; expires_in_seconds: number };

const EXPORT_FORMATS = [
  { value: "csv", label: "CSV" },
  { value: "parquet", label: "Parquet" },
  { value: "xlsx", label: "Excel (.xlsx)" },
] as const;

const INITIAL_ROW_BLOCK_SIZE = 50;
const MAX_QUERY_ROWS = 100_000;
const MAX_DISTINCT_VALUES = 25;

export {
  type CellValue,
  type QueryRowBlock,
  type QueryRow,
  type QueryRowsRequest,
  type ResultViewState,
  type QueryRunResponse,
  type QueryRunRequest,
  type FileQueryRunRequest,
  type QueryRunBody,
  type FileSchemaRequest,
  type ExportRequest,
  type FetchExport,
  type FetchQueryRows,
  type StringFilterModel,
  type ValueOptionsResult,
  type ResultSchema,
  type DemoSourceInfo,
  type DemoThreadReply,
  type JsonResultPage,
  type FetchJsonPage,
  type FetchValueOptions,
  type ValueOptionsRequest,
  type HostedReader,
  type HostedSourceInfo,
  type ViewerSourceInfo,
  type ViewerApi,
  type ResultApi,
  EXPORT_FORMATS,
  type ExportFormat,
  type ExportLink,
  INITIAL_ROW_BLOCK_SIZE,
  MAX_QUERY_ROWS,
  MAX_DISTINCT_VALUES,
};
