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
export type SavedView = { id: string; name: string; revision: number; definition: SavedViewDefinition };
export type Preferences = { theme: "dark" | "light"; revision: number };
export type StoredViewerState = {
  scope: { team_id: string; user_id: string; file_id: string };
  preferences: Preferences;
  views: SavedView[];
};
export type SaveViewRequest = {
  name: string;
  definition: SavedViewDefinition;
  view_id?: string;
  expected_revision?: number;
};
export type DeleteViewRequest = { view_id: string; expected_revision: number };
export type DeletedView = { id: string };
export type ViewerStateApi = {
  sessionKey: string;
  load: (signal?: AbortSignal) => Promise<StoredViewerState>;
  saveView: (request: SaveViewRequest) => Promise<SavedView>;
  deleteView: (request: DeleteViewRequest) => Promise<DeletedView>;
  savePreferences: (theme: Preferences["theme"], expectedRevision: number) => Promise<Preferences>;
};

export type ViewOperationOutcome =
  | { status: "success"; revision: number }
  | { status: "conflict"; revision: number }
  | { status: "cancelled" }
  | { status: "error"; message: string };
