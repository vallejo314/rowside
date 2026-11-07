import { useCallback, useState } from "react";
import type { QueryRunResponse, ResultViewState } from "../api/contracts";
import type { DatabaseCatalog } from "../api/databaseApi";
import type { DatabaseSavedView } from "../api/databaseStateApi";
import type { ColumnLayout } from "../viewer/contracts";

type ResourceSession = {
  draft: string;
  catalog: DatabaseCatalog | null;
  catalogError: string | null;
  result: (QueryRunResponse & { sql: string }) | null;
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

const EMPTY_GRID: ResultViewState = { sorts: [], filters: {} };

const EMPTY_SESSION: ResourceSession = {
  draft: "",
  catalog: null,
  catalogError: null,
  result: null,
  grid: EMPTY_GRID,
  firstBlockState: EMPTY_GRID,
  columns: [],
  resultView: "table",
  views: null,
  viewsError: null,
  viewsNeedReload: true,
  activeView: null,
  viewName: "",
  notice: null,
};

/** Store drafts and results by resource ID, applying updates to the latest session. */
function useDatabaseReaderSessions(selectedId: string) {
  const [sessions, setSessions] = useState<Record<string, ResourceSession>>({});
  const session = sessions[selectedId] ?? EMPTY_SESSION;
  const updateSession = useCallback((id: string, update: (current: ResourceSession) => ResourceSession) => {
    setSessions((current) => {
      const previous = current[id] ?? EMPTY_SESSION;
      const next = update(previous);
      return next === previous ? current : { ...current, [id]: next };
    });
  }, []);

  return { sessions, session, updateSession };
}

export { type ResourceSession, EMPTY_GRID, useDatabaseReaderSessions };
