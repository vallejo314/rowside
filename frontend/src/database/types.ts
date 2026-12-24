/**
 * Database reader domain, saved-view, recovery, session, and API client type definitions.
 *
 * Shared across database engines, catalog/explorer UI, local recovery storage,
 * and authenticated database API clients.
 */

import type { ResultApi, QueryRunResponse, QueryRunRequest, ResultViewState } from "../api/types";
import type {
  ColumnLayout,
  GridPosition,
  JsonPosition,
  ResultView,
  CopyToPrivateRequest,
  DeletedView,
  DeleteViewRequest,
  SavedView,
  SaveViewRequest,
  ShareViewRequest,
  UpdateSharedViewRequest,
  ViewerLaunchContext,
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
type DatabaseQueryTarget = { schema: string; relation: string };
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
type DatabaseScope = { team_id: string; user_id: string };
type RecoveryRevision = { at: number; sequence: number; writer: string };
type DatabaseReadingPosition = {
  tablePosition: GridPosition | null;
  jsonPosition: JsonPosition | null;
  pagePosition: number | null;
};
type DatabaseResultDefinition = DatabaseReadingPosition & {
  sql: string;
  grid: ResultViewState;
  columns: ColumnLayout[];
  mode: ResultView;
};
type RecoverableDatabaseResult = { execution: RecoveryRevision; definition: DatabaseResultDefinition | null };
type DatabaseLaunch = {
  resource_id: string | null;
  launch: ViewerLaunchContext;
  initial_view: DatabaseSharedTarget | null;
};
type DatabaseStoredState = { views: DatabaseSavedView[]; initial_view: DatabaseSharedTarget | null };

type DatabaseReaderSession = {
  draft: string;
  catalog: DatabaseCatalog | null;
  catalogError: string | null;
  result: (QueryRunResponse & { sql: string }) | null;
  recoverableResult: RecoverableDatabaseResult | null;
  executedHere: boolean;
  readingPosition: DatabaseReadingPosition;
  grid: ResultViewState;
  firstBlockState: ResultViewState;
  columns: ColumnLayout[];
  resultView: "table" | "json";
  views: DatabaseSavedView[] | null;
  viewsError: string | null;
  viewsNeedReload: boolean;
  activeView: DatabaseSavedView | null;
  viewName: string;
  notice: string | null;
};

type DatabaseExplorerState = { search: string; expanded: Record<string, boolean>; selected: string[] };
type PendingDatabaseView = { name: string; first: boolean };

type DatabaseQueryApi = ResultApi & {
  fetchCatalog: (signal?: AbortSignal) => Promise<DatabaseCatalog>;
  fetchRun: (request: QueryRunRequest, signal?: AbortSignal) => Promise<QueryRunResponse>;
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
  type DatabaseQueryTarget,
  type DatabaseSavedViewDefinition,
  type DatabaseSavedView,
  type DatabaseSharedTarget,
  type DatabaseScope,
  type RecoveryRevision,
  type DatabaseReadingPosition,
  type DatabaseResultDefinition,
  type RecoverableDatabaseResult,
  type DatabaseLaunch,
  type DatabaseStoredState,
  type DatabaseReaderSession,
  type DatabaseExplorerState,
  type PendingDatabaseView,
  type DatabaseQueryApi,
  type DatabaseStateApi,
};
