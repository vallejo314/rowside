/**
 * Shared viewer state, saved-view, column-layout, recovery, and operation-outcome
 * type definitions used across file and database readers.
 */

import type { ResultViewState } from "../api/types";
import type { WorkbookSelection } from "../workbook/types";

type ColumnLayout = {
  column: string;
  data_type: string;
  width: number;
  flex: number | null;
  hidden: boolean;
  pinned: "left" | "right" | null;
};

type SavedSource = { kind?: "file"; file_id: string; workbook: WorkbookSelection | null };
type ResultSettings = { grid: ResultViewState; columns: ColumnLayout[] };
type GridPosition = { row: number; column: string | null };
type ReaderPosition = GridPosition & { page: number };
type JsonPosition = { row: number; offset: number };
type ResultView = "table" | "json";
type QueryRecovery = {
  sql?: string;
  settings?: ResultSettings;
  position?: ReaderPosition;
  jsonPosition?: JsonPosition | null;
  resultView?: ResultView;
};
type SavedViewDefinition = ResultSettings & {
  version: 1;
  source: SavedSource;
  sql: string;
  result_view: ResultView;
};
type ViewKind = "private" | "shared";
type ViewerRecovery = { reference: string; expires_at: number };
type ViewReference = { kind: ViewKind; id: string; revision: number };
type SavedView<Definition = SavedViewDefinition> = ViewReference & {
  name: string;
  definition: Definition;
  reply_warning?: string | null;
};
type SharedViewTarget = { source: SavedSource; view: SavedView | null };
type ViewerLaunchContext = {
  thread: { channel_id: string; thread_ts: string } | null;
  message?: { channel_id: string; message_ts: string } | null;
  shared_view_id: string | null;
};
type Preferences = { theme: "dark" | "light"; revision: number };
type StoredViewerState = {
  scope: { team_id: string; user_id: string; file_id: string };
  preferences: Preferences;
  views: SavedView[];
  launch?: ViewerLaunchContext;
  initial_view?: SharedViewTarget | null;
};
type SaveViewRequest<Definition = SavedViewDefinition> = {
  name: string;
  definition: Definition;
  view_id?: string;
  expected_revision?: number;
};
type DeleteViewRequest = { view_id: string; expected_revision: number };
type ShareViewRequest = {
  private_view_id: string;
  expected_revision: number;
  name: string;
  operation_id: string;
};
type CopyToPrivateRequest = { shared_view_id: string; expected_revision: number };
type UpdateSharedViewRequest<Definition = SavedViewDefinition> = {
  view_id: string;
  expected_revision: number;
  name: string;
  definition: Definition;
};
type SavePreferencesRequest = { theme: Preferences["theme"]; expected_revision: number };
type DeletedView = { id: string };
type ViewerStateApi = {
  sessionKey: string;
  load: (signal?: AbortSignal) => Promise<StoredViewerState>;
  saveView: (request: SaveViewRequest) => Promise<SavedView>;
  deleteView: (request: DeleteViewRequest) => Promise<DeletedView>;
  getShared?: (id: string, signal?: AbortSignal) => Promise<SharedViewTarget>;
  shareView?: (request: ShareViewRequest) => Promise<SavedView>;
  updateShared?: (request: UpdateSharedViewRequest) => Promise<SavedView>;
  deleteShared?: (request: DeleteViewRequest) => Promise<DeletedView>;
  copyToPrivate?: (request: CopyToPrivateRequest) => Promise<SavedView>;
  savePreferences: (request: SavePreferencesRequest) => Promise<Preferences>;
};

type ViewOperationOutcome =
  | { status: "success"; revision: number }
  | { status: "conflict"; revision: number }
  | { status: "cancelled" }
  | { status: "error"; message: string };

export {
  type ColumnLayout,
  type ResultSettings,
  type GridPosition,
  type ReaderPosition,
  type JsonPosition,
  type ResultView,
  type QueryRecovery,
  type SavedSource,
  type SavedViewDefinition,
  type ViewKind,
  type ViewerRecovery,
  type ViewReference,
  type SavedView,
  type SharedViewTarget,
  type ViewerLaunchContext,
  type Preferences,
  type StoredViewerState,
  type SaveViewRequest,
  type DeleteViewRequest,
  type ShareViewRequest,
  type CopyToPrivateRequest,
  type UpdateSharedViewRequest,
  type SavePreferencesRequest,
  type DeletedView,
  type ViewerStateApi,
  type ViewOperationOutcome,
};
