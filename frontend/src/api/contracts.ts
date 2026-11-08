import type { WorkbookApi, WorkbookDataset } from "../workbook/contracts";
import type { SavedViewDefinition, ViewerStateApi } from "../viewer/contracts";

type CellValue = string | number | boolean | null;

type QueryRowBlock = {
  columns: Array<{ name: string; data_type: string }>;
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

type FetchQueryRows = (request: QueryRowsRequest, signal?: AbortSignal) => Promise<QueryRowBlock>;

type StringFilterModel =
  { kind: "text"; operator: "contains" | "equals"; value: string } | { kind: "values"; values: Array<string | null> };

type ValueOptionsResult =
  { kind: "values"; values: Array<string | null> } | { kind: "too_many" } | { kind: "too_long" };

type ResultSchema = {
  columns: Array<{ name: string; data_type: string }>;
};

type DemoSourceInfo = {
  kind: "generated" | "slack_file";
  filename: string;
};

type JsonResultPage = {
  records: string[];
  start_row: number;
  end_of_result: boolean;
};

type FetchJsonPage = (request: QueryRowsRequest, signal?: AbortSignal) => Promise<JsonResultPage>;
type FetchValueOptions = (resultId: string, column: string, signal?: AbortSignal) => Promise<ValueOptionsResult>;

type HostedReader =
  | { format: "parquet" }
  | { format: "csv" }
  | { format: "json"; layout: "auto" | "newline_delimited" }
  | { format: "xlsx" };
type HostedSourceInfo = { kind: "viewer_file"; filename: string; size_bytes: number; reader: HostedReader };
type ViewerSourceInfo = DemoSourceInfo | HostedSourceInfo;

type ViewerApi = {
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
  fetchValues: FetchValueOptions;
};

const EXPORT_FORMATS = [
  { value: "csv", label: "CSV" },
  { value: "parquet", label: "Parquet" },
  { value: "xlsx", label: "Excel (.xlsx)" },
] as const;
type ExportFormat = (typeof EXPORT_FORMATS)[number]["value"];

type ExportLink = { download_path: string; expires_in_seconds: number };

const INITIAL_ROW_BLOCK_SIZE = 50;
const MAX_DISTINCT_VALUES = 25;

export {
  type CellValue,
  type QueryRowBlock,
  type QueryRow,
  type QueryRowsRequest,
  type ResultViewState,
  type QueryRunResponse,
  type FetchQueryRows,
  type StringFilterModel,
  type ValueOptionsResult,
  type ResultSchema,
  type DemoSourceInfo,
  type JsonResultPage,
  type FetchJsonPage,
  type FetchValueOptions,
  type HostedReader,
  type HostedSourceInfo,
  type ViewerSourceInfo,
  type ViewerApi,
  EXPORT_FORMATS,
  type ExportFormat,
  type ExportLink,
  INITIAL_ROW_BLOCK_SIZE,
  MAX_DISTINCT_VALUES,
};
