import type { QueryRunResponse } from "../../src/api/types";
import type { DatabaseCatalog, DatabaseSavedView } from "../../src/database/types";
import type { SavedView, StoredViewerState } from "../../src/viewer/types";
import type { WorkbookCatalog, WorkbookDataset, WorkbookPreview } from "../../src/workbook/types";

type BaselineKind = "file" | "database" | "workbook";
type BaselineTheme = "light" | "dark";
type FixtureRoute = { method: "get" | "post"; path: string; body: unknown; status?: number; pending?: boolean };
const LONG_NAME = "Quarterly Customer Orders — International Distribution and Reconciliation";
const LONG_VALUE = "Customer delivery instructions: ".repeat(20) + "End of complete value.";
const ROW = {
  id: 9007199254740993n,
  status: "Awaiting International Reconciliation",
  customer_delivery_instructions: LONG_VALUE,
};
const RESULT: QueryRunResponse = {
  result_id: "mobile-baseline-result",
  block: {
    columns: [
      { name: "id", data_type: "BIGINT" },
      { name: "status", data_type: "VARCHAR" },
      { name: "customer_delivery_instructions", data_type: "VARCHAR" },
    ],
    // The table API sends integers outside JavaScript's safe range as strings.
    rows: [[ROW.id.toString(), ROW.status, ROW.customer_delivery_instructions]],
    start_row: 0,
    end_of_result: true,
  },
};
const FILE_VIEW: SavedView = {
  kind: "shared",
  id: "a".repeat(32),
  name: LONG_NAME,
  revision: 1,
  definition: {
    version: 1,
    source: { kind: "file", file_id: "F-MOBILE", workbook: null },
    sql: "SELECT * FROM data",
    grid: { sorts: [], filters: {} },
    columns: [],
    result_view: "table",
  },
};
const DATABASE_VIEW: DatabaseSavedView = {
  ...FILE_VIEW,
  definition: {
    ...FILE_VIEW.definition,
    version: 3,
    source: { kind: "database", resource_id: "mobile-analytics", engine: "postgres" },
    sql: "SELECT * FROM demo.orders",
  },
};
const DATABASE_CATALOG: DatabaseCatalog = {
  database_name: "mobile_analytics",
  columns: RESULT.block.columns.map((column) => ({
    schema_name: "demo",
    table_name: "orders",
    column_name: column.name,
    data_type: column.data_type,
    relation_kind: "table",
  })),
};
const DATASET: WorkbookDataset = {
  dataset_id: "b".repeat(32),
  sheet_name: LONG_NAME,
  rectangle: { top: 1, left: 1, bottom: 2, right: 3 },
  columns: RESULT.block.columns,
  row_count: 1,
  warnings: ["Uses saved formula results."],
};
const WORKBOOK_CATALOG: WorkbookCatalog = {
  notice: DATASET.warnings[0],
  sheets: [
    {
      sheet_id: "1",
      name: LONG_NAME,
      hidden: false,
      tables: [
        {
          name: "InternationalCustomerOrdersReconciliation",
          rectangle: DATASET.rectangle,
          columns: RESULT.block.columns.map((column) => column.name),
          header_rows: 1,
          totals_rows: 0,
        },
      ],
    },
  ],
};
const WORKBOOK_PREVIEW: WorkbookPreview = {
  rectangle: DATASET.rectangle,
  rows: [RESULT.block.columns.map((column) => column.name), ...RESULT.block.rows].map((row) =>
    row.map((value) => ({ value, formula: false, missing_cache: false, error: false, truncated: false })),
  ),
  merges: [],
};

/** Return fixed reader responses with an optional shared file launch. */
function baselineRoutes(kind: BaselineKind, theme: BaselineTheme, { fileShared = true } = {}): FixtureRoute[] {
  const prefix = kind === "database" ? "/api/viewer/database" : "/api/viewer";
  const routes: FixtureRoute[] = [
    { method: "post", path: `${prefix}/query/run`, body: RESULT },
    { method: "post", path: `${prefix}/query/rows`, body: RESULT.block },
    {
      method: "post",
      path: `${prefix}/query/json`,
      body: {
        records: [
          `{\n  "id": ${ROW.id},\n  "status": ${JSON.stringify(ROW.status)},\n  "customer_delivery_instructions": ${JSON.stringify(ROW.customer_delivery_instructions)}\n}`,
        ],
        start_row: 0,
        end_of_result: true,
      },
    },
    { method: "post", path: `${prefix}/query/values`, body: { kind: "values", values: [RESULT.block.rows[0][1]] } },
    {
      method: "post",
      path: `${prefix}/query/export/csv`,
      body: { download_path: `${prefix}/query/download/csv/synthetic-mobile-ticket`, expires_in_seconds: 120 },
    },
  ];
  if (kind === "database") {
    return [
      ...routes,
      {
        method: "get",
        path: `${prefix}/launch`,
        body: {
          resource_id: "mobile-analytics",
          launch: { thread: null, shared_view_id: DATABASE_VIEW.id },
          initial_view: { source: DATABASE_VIEW.definition.source, view: DATABASE_VIEW },
        },
      },
      {
        method: "get",
        path: `${prefix}/resources`,
        body: [{ id: "mobile-analytics", label: LONG_NAME, kind: "postgres" }],
      },
      { method: "get", path: `${prefix}/mobile-analytics/catalog`, body: DATABASE_CATALOG },
      { method: "get", path: `${prefix}/mobile-analytics/state`, body: { views: [DATABASE_VIEW], initial_view: null } },
    ];
  }
  const state: StoredViewerState = {
    scope: { team_id: "T-MOBILE", user_id: "U-MOBILE", file_id: "F-MOBILE" },
    preferences: { theme, revision: 0 },
    views: fileShared ? [FILE_VIEW] : [],
    launch: { thread: null, shared_view_id: kind === "file" && fileShared ? FILE_VIEW.id : null },
    initial_view: kind === "file" && fileShared ? { source: FILE_VIEW.definition.source, view: FILE_VIEW } : null,
  };
  return [
    ...routes,
    {
      method: "get",
      path: `${prefix}/source`,
      body: {
        filename: `${LONG_NAME.replaceAll(" ", "_")}.${kind === "workbook" ? "xlsx" : "parquet"}`,
        size_bytes: 12000,
        reader: { format: kind === "workbook" ? "xlsx" : "parquet" },
      },
    },
    { method: "get", path: `${prefix}/state`, body: state },
    { method: "get", path: `${prefix}/schema`, body: { columns: RESULT.block.columns } },
    { method: "post", path: `${prefix}/query/apply`, body: { ...RESULT, dataset: null } },
    { method: "get", path: `${prefix}/workbook`, body: WORKBOOK_CATALOG },
    { method: "post", path: `${prefix}/workbook/preview`, body: WORKBOOK_PREVIEW },
    { method: "post", path: `${prefix}/workbook/inspect`, body: DATASET },
    { method: "post", path: `${prefix}/workbook/select`, body: DATASET },
  ];
}

export { baselineRoutes, type BaselineKind, type BaselineTheme, type FixtureRoute };
