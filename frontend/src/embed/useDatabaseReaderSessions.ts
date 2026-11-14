import { useCallback, useState } from "react";
import type { ResultViewState } from "../api/types";
import type { DatabaseReaderSession } from "../database/types";

const EMPTY_GRID: ResultViewState = { sorts: [], filters: {} };

const EMPTY_SESSION: DatabaseReaderSession = {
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
  const [sessions, setSessions] = useState(() => new Map<string, DatabaseReaderSession>());
  const session = sessions.get(selectedId) ?? EMPTY_SESSION;
  const updateSession = useCallback((id: string, update: (current: DatabaseReaderSession) => DatabaseReaderSession) => {
    setSessions((current) => {
      const previous = current.get(id) ?? EMPTY_SESSION;
      const next = update(previous);
      return next === previous ? current : new Map(current).set(id, next);
    });
  }, []);

  return { sessions, session, updateSession };
}

export { EMPTY_GRID, useDatabaseReaderSessions };
