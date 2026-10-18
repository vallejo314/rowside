import type { ResultViewState } from "../api/contracts";
import type { WorkbookSelection } from "../workbook/contracts";

export type ColumnLayout = {
  column: string;
  data_type: string;
  width: number;
  flex: number | null;
  hidden: boolean;
  pinned: "left" | "right" | null;
};

export type SavedSource = { file_id: string; workbook: WorkbookSelection | null };
export type SavedViewDefinition = {
  version: 1;
  source: SavedSource;
  sql: string;
  grid: ResultViewState;
  columns: ColumnLayout[];
  result_view: "table" | "json";
};
export type ViewKind = "private" | "shared";
export type ViewReference = { kind: ViewKind; id: string; revision: number };
export type SavedView = ViewReference & {
  name: string;
  definition: SavedViewDefinition;
  reply_warning?: string | null;
};
export type SharedViewTarget = { source: SavedSource; view: SavedView | null };
export type ViewerLaunchContext = {
  thread: { channel_id: string; thread_ts: string } | null;
  shared_view_id: string | null;
};
export type Preferences = { theme: "dark" | "light"; revision: number };
export type StoredViewerState = {
  scope: { team_id: string; user_id: string; file_id: string };
  preferences: Preferences;
  views: SavedView[];
  launch?: ViewerLaunchContext;
  initial_view?: SharedViewTarget | null;
};
export type SaveViewRequest = {
  name: string;
  definition: SavedViewDefinition;
  view_id?: string;
  expected_revision?: number;
};
export type DeleteViewRequest = { view_id: string; expected_revision: number };
export type ShareViewRequest = {
  private_view_id: string;
  expected_revision: number;
  name: string;
  operation_id: string;
};
export type CopyToPrivateRequest = { shared_view_id: string; expected_revision: number };
export type UpdateSharedViewRequest = {
  view_id: string;
  expected_revision: number;
  name: string;
  definition: SavedViewDefinition;
};
export type DeletedView = { id: string };
export type ViewerStateApi = {
  sessionKey: string;
  load: (signal?: AbortSignal) => Promise<StoredViewerState>;
  saveView: (request: SaveViewRequest) => Promise<SavedView>;
  deleteView: (request: DeleteViewRequest) => Promise<DeletedView>;
  getShared?: (id: string, signal?: AbortSignal) => Promise<SharedViewTarget>;
  shareView?: (request: ShareViewRequest) => Promise<SavedView>;
  updateShared?: (request: UpdateSharedViewRequest) => Promise<SavedView>;
  deleteShared?: (request: DeleteViewRequest) => Promise<DeletedView>;
  copyToPrivate?: (request: CopyToPrivateRequest) => Promise<SavedView>;
  savePreferences: (theme: Preferences["theme"], expectedRevision: number) => Promise<Preferences>;
};

export type ViewOperationOutcome =
  | { status: "success"; revision: number }
  | { status: "conflict"; revision: number }
  | { status: "cancelled" }
  | { status: "error"; message: string };
