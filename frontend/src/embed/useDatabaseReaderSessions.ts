import { useCallback, useRef, useState } from "react";
import type { ResultViewState } from "../api/types";
import type { DatabaseReaderSession, DatabaseReadingPosition } from "../database/types";

const EMPTY_GRID: ResultViewState = { sorts: [], filters: {} };
const EMPTY_POSITION: DatabaseReadingPosition = { tablePosition: null, jsonPosition: null, pagePosition: null };

const EMPTY_SESSION: DatabaseReaderSession = {
  draft: "",
  catalog: null,
  catalogError: null,
  result: null,
  recoverableResult: null,
  executedHere: false,
  readingPosition: EMPTY_POSITION,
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
  const currentSessions = useRef(sessions);
  const allowed = useRef<ReadonlySet<string> | null>(null);
  const session = sessions.get(selectedId) ?? EMPTY_SESSION;
  const getSession = useCallback((id: string) => currentSessions.current.get(id) ?? EMPTY_SESSION, []);
  const updateSession = useCallback(
    (id: string, update: (current: DatabaseReaderSession) => DatabaseReaderSession) => {
      if (allowed.current && !allowed.current.has(id)) return;
      const previous = getSession(id);
      const next = update(previous);
      if (next === previous) return;
      currentSessions.current = new Map(currentSessions.current).set(id, next);
      setSessions(currentSessions.current);
    },
    [getSession],
  );
  const retainSessions = useCallback((keys: ReadonlySet<string>) => {
    allowed.current = keys;
    const current = currentSessions.current;
    const next = new Map([...current].filter(([key]) => keys.has(key)));
    if (next.size === current.size) return;
    currentSessions.current = next;
    setSessions(next);
  }, []);

  return { sessions, session, getSession, updateSession, retainSessions };
}

export { EMPTY_GRID, EMPTY_POSITION, useDatabaseReaderSessions };
