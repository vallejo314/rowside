import type {
  ExportFormat,
  ExportLink,
  FetchJsonPage,
  FetchQueryRows,
  FetchValueOptions,
  QueryRunResponse,
  ResultViewState,
} from "../api/types";
import type {
  ColumnLayout,
  CopyToPrivateRequest,
  DeletedView,
  DeleteViewRequest,
  SavedView,
  SaveViewRequest,
  ShareViewRequest,
  UpdateSharedViewRequest,
} from "../viewer/types";

type DatabaseResource = { id: string; label: string; kind: "postgres" | "starrocks" };
type DatabaseColumn = {
  schema_name: string;
  table_name: string;
  column_name: string;
  data_type: string;
  relation_kind: "table" | "view";
};
type DatabaseCatalog = { database_name?: string; columns: DatabaseColumn[] };
type DatabaseSavedViewDefinition = (
  | { version: 2; source: { kind: "database"; resource_id: string; engine?: "postgres" } }
  | { version: 3; source: { kind: "database"; resource_id: string; engine: DatabaseResource["kind"] } }
) & {
  sql: string;
  grid: ResultViewState;
  columns: ColumnLayout[];
  result_view: "table" | "json";
};
type DatabaseSavedView = SavedView<DatabaseSavedViewDefinition>;
type DatabaseSharedTarget = { source: DatabaseSavedViewDefinition["source"]; view: DatabaseSavedView | null };
type DatabaseLaunch = {
  resource_id: string | null;
  launch: { thread: { channel_id: string; thread_ts: string } | null; shared_view_id: string | null };
  initial_view: DatabaseSharedTarget | null;
};
type DatabaseStoredState = { views: DatabaseSavedView[]; initial_view: DatabaseSharedTarget | null };

type DatabaseQueryApi = {
  fetchCatalog: (signal?: AbortSignal) => Promise<DatabaseCatalog>;
  fetchRun: (sql: string, signal?: AbortSignal, state?: ResultViewState) => Promise<QueryRunResponse>;
  fetchRows: FetchQueryRows;
  fetchJson: FetchJsonPage;
  fetchValues: FetchValueOptions;
  fetchExport: (
    format: ExportFormat,
    resultId: string,
    state: ResultViewState,
    signal?: AbortSignal,
  ) => Promise<ExportLink>;
};

type DatabaseStateApi = {
  load: (signal?: AbortSignal) => Promise<DatabaseStoredState>;
  getShared: (id: string, signal?: AbortSignal) => Promise<DatabaseSharedTarget>;
  saveView: (request: SaveViewRequest<DatabaseSavedViewDefinition>) => Promise<DatabaseSavedView>;
  updateShared: (request: UpdateSharedViewRequest<DatabaseSavedViewDefinition>) => Promise<DatabaseSavedView>;
  shareView: (request: ShareViewRequest) => Promise<DatabaseSavedView>;
  copyToPrivate: (request: CopyToPrivateRequest) => Promise<DatabaseSavedView>;
  deleteView: (request: DeleteViewRequest) => Promise<DeletedView>;
  deleteShared: (request: DeleteViewRequest) => Promise<DeletedView>;
};

export {
  type DatabaseResource,
  type DatabaseColumn,
  type DatabaseCatalog,
  type DatabaseSavedViewDefinition,
  type DatabaseSavedView,
  type DatabaseSharedTarget,
  type DatabaseLaunch,
  type DatabaseStoredState,
  type DatabaseQueryApi,
  type DatabaseStateApi,
};
