/**
 * Virtualized JSON result viewer backed by `react-virtuoso`.
 *
 * Streams paginated JSON records with window-local line numbering, restores
 * saved reading positions, handles shortened results with a reset notice, and
 * pauses fetches while hidden.
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Button } from "@mantine/core";
import { Virtuoso, type Components, type ListRange } from "react-virtuoso";
import { JsonDocumentFooter, JsonDocumentHeader, JsonRecordText, type JsonDisplayContext } from "./JsonRecordText";
import { INVALID_JSON_PAGE_MESSAGE, INVALID_JSON_RECORD_MESSAGE, validateJsonPage } from "./jsonValidation";
import { type FetchJsonPage } from "../api/types";
import type { JsonPosition } from "../viewer/types";
import { useJsonPosition } from "./useJsonPosition";
import {
  appendJsonPage,
  createJsonFeed,
  JSON_PAGE_SIZE,
  JSON_ROWS_CHANGED_MESSAGE,
  jsonLineAt,
  jsonRecordAt,
  nextJsonPageStart,
  restoreJsonPage,
  type JsonFeedRecord,
  type JsonFeed,
} from "./jsonResultFeed";
import { EXPIRED_RESULT_MESSAGE } from "../api/responses";
import { type ResultViewState } from "../api/types";

type JsonResultViewProps = {
  resultId: string;
  gridState: ResultViewState;
  visible: boolean;
  fetchJson: FetchJsonPage;
  initialPosition?: JsonPosition | null;
  restoreKey?: number;
  onPositionChange?: (position: JsonPosition, authored?: boolean) => void;
  onViewportReady?: () => void;
};
type JsonWindowProps = JsonResultViewProps & {
  initialPosition: JsonPosition | null;
  notice: boolean;
  focusOnLoad: boolean;
  onStartBeginning: () => void;
  onPastEnd: () => void;
};
type JsonReaderProps = Pick<JsonResultViewProps, "visible" | "onPositionChange"> & {
  feed: JsonFeed;
  initialPosition: JsonPosition | null;
  onViewportReady?: (element: HTMLElement) => void;
  onRangeChanged: (range: ListRange) => void;
  pump: () => void;
};

const PREFETCH_ROWS = 10;
const JSON_COMPONENTS: Components<JsonFeedRecord, JsonDisplayContext> = {
  Header: JsonDocumentHeader,
  Footer: JsonDocumentFooter,
};

/**
 * Render a virtualized JSON array view for `resultId`, resetting when `resultId`, `gridState`, or `restoreKey` changes.
 *
 * Starts at the `JSON_PAGE_SIZE` boundary containing `initialPosition.row`. If
 * a resumed nonzero window returns an empty final page, resets to row `0` with
 * a shortened-result notice; offers `Start From Beginning` whenever `startRow > 0`.
 */
function JsonResultView(props: JsonResultViewProps) {
  return <JsonResultSession key={JSON.stringify([props.resultId, props.gridState, props.restoreKey])} {...props} />;
}

function JsonResultSession(props: JsonResultViewProps) {
  const { onPositionChange } = props;
  const [position, setPosition] = useState(props.initialPosition ?? null);
  const [notice, setNotice] = useState(false);
  const [focusOnLoad, setFocusOnLoad] = useState(false);
  const startBeginning = useCallback(() => {
    onPositionChange?.({ row: 0, offset: 0 }, true);
    setPosition({ row: 0, offset: 0 });
    setNotice(false);
    setFocusOnLoad(true);
  }, [onPositionChange]);
  const pastEnd = useCallback(() => {
    setPosition({ row: 0, offset: 0 });
    setNotice(true);
    setFocusOnLoad(false);
  }, []);
  return (
    <JsonWindow
      key={position?.row ?? 0}
      {...props}
      initialPosition={position}
      notice={notice}
      focusOnLoad={focusOnLoad}
      onStartBeginning={startBeginning}
      onPastEnd={pastEnd}
    />
  );
}

function JsonWindow({
  resultId,
  gridState,
  visible,
  fetchJson,
  initialPosition,
  onPositionChange,
  onViewportReady,
  notice,
  focusOnLoad,
  onStartBeginning,
  onPastEnd,
}: JsonWindowProps) {
  const section = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    if (focusOnLoad && document.activeElement === document.body) section.current?.focus({ preventScroll: true });
  }, [focusOnLoad]);
  const onReaderReady = useCallback(
    (element: HTMLElement) => {
      if (focusOnLoad && document.activeElement === section.current) element.focus({ preventScroll: true });
      onViewportReady?.();
    },
    [focusOnLoad, onViewportReady],
  );
  const startRow = Math.floor((initialPosition?.row ?? 0) / JSON_PAGE_SIZE) * JSON_PAGE_SIZE;
  const [feed, setFeed] = useState(() => createJsonFeed(startRow));
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const feedRef = useRef(feed);
  const loadingRef = useRef(false);
  const errorRef = useRef<string | null>(null);
  const requestRef = useRef<AbortController | null>(null);
  const rangeRef = useRef<ListRange>({ startIndex: startRow, endIndex: initialPosition?.row ?? startRow });
  const pumpRef = useRef<() => void>(() => {});

  // Use one request slot for new pages and refetches.
  const loadPage = useCallback(
    (startRow: number) => {
      if (!visible || loadingRef.current || errorRef.current) return;
      const controller = new AbortController();
      requestRef.current = controller;
      loadingRef.current = true;
      setLoading(true);
      const request = { result_id: resultId, start_row: startRow, end_row: startRow + JSON_PAGE_SIZE, ...gridState };
      void Promise.resolve()
        .then(() => (controller.signal.aborted ? undefined : fetchJson(request, controller.signal)))
        .then((page) => {
          if (controller.signal.aborted) return;
          validateJsonPage(page, startRow);
          if (
            feedRef.current.nextRow === feedRef.current.startRow &&
            startRow > 0 &&
            page.end_of_result &&
            page.records.length === 0
          ) {
            requestRef.current = null;
            loadingRef.current = false;
            controller.abort();
            onPastEnd();
            return;
          }
          const next =
            startRow === feedRef.current.nextRow
              ? appendJsonPage(feedRef.current, page)
              : restoreJsonPage(feedRef.current, page);
          feedRef.current = next;
          setFeed(next);
          errorRef.current = null;
          setError(null);
        })
        .catch((reason: unknown) => {
          if (controller.signal.aborted) return;
          const message =
            reason instanceof SyntaxError
              ? INVALID_JSON_PAGE_MESSAGE
              : reason instanceof Error
                ? reason.message
                : "Could not load JSON rows.";
          errorRef.current = message;
          setError(message);
        })
        .finally(() => {
          if (requestRef.current === controller) {
            requestRef.current = null;
            loadingRef.current = false;
            setLoading(false);
            pumpRef.current();
          }
        });
    },
    [visible, resultId, gridState, fetchJson, onPastEnd],
  );

  const pump = useCallback(() => {
    const { startIndex, endIndex } = rangeRef.current;
    const startRow = nextJsonPageStart(feedRef.current, startIndex, endIndex, PREFETCH_ROWS);
    if (startRow !== null) loadPage(startRow);
  }, [loadPage]);
  useLayoutEffect(() => {
    pumpRef.current = pump;
  }, [pump]);

  useEffect(() => {
    if (visible) pump();
    return () => {
      const request = requestRef.current;
      if (!request) return;
      requestRef.current = null;
      loadingRef.current = false;
      request.abort();
      setLoading(false);
    };
  }, [visible, pump]);

  const onRangeChanged = useCallback(
    (range: ListRange) => {
      rangeRef.current = range;
      pump();
    },
    [pump],
  );

  function retry() {
    errorRef.current = null;
    setError(null);
    pump();
  }

  const rangeLabel =
    feed.nextRow === feed.startRow
      ? feed.endOfResult
        ? "No objects"
        : "JSON result"
      : feed.startRow > 0
        ? `Objects ${feed.startRow + 1}–${feed.nextRow} · Local line numbers`
        : `${feed.nextRow} ${feed.endOfResult ? "objects" : "objects loaded"}`;
  const target = useMemo(
    () =>
      initialPosition && feed.endOfResult && feed.nextRow > feed.startRow && initialPosition.row >= feed.nextRow
        ? { row: feed.nextRow - 1, offset: 0 }
        : initialPosition,
    [initialPosition, feed.endOfResult, feed.nextRow, feed.startRow],
  );
  useEffect(() => {
    if (!visible || !feed.endOfResult || feed.nextRow !== feed.startRow) return;
    if (initialPosition) onPositionChange?.({ row: 0, offset: 0 });
    onViewportReady?.();
  }, [visible, feed.endOfResult, feed.nextRow, feed.startRow, initialPosition, onPositionChange, onViewportReady]);

  return (
    <section ref={section} className="viewer__json" aria-label="SQL result as JSON" tabIndex={-1}>
      <div className="viewer__json-header">
        <span>{rangeLabel}</span>
        {feed.startRow > 0 && (
          <Button size="xs" variant="subtle" onClick={onStartBeginning}>
            Start From Beginning
          </Button>
        )}
        {loading && visible && <span role="status">Loading JSON…</span>}
      </div>
      {notice && (
        <p className="viewer__json-notice" role="status">
          This result ends before your saved position. Showing the beginning.
        </p>
      )}
      {error && (
        <p className="viewer__error" role="alert">
          {error}
          {![EXPIRED_RESULT_MESSAGE, INVALID_JSON_RECORD_MESSAGE, JSON_ROWS_CHANGED_MESSAGE].includes(error) && (
            <Button type="button" variant="subtle" size="xs" onClick={retry}>
              Retry
            </Button>
          )}
        </p>
      )}
      {feed.endOfResult && feed.nextRow === feed.startRow ? (
        <div className="viewer__json-empty">[]</div>
      ) : feed.nextRow > feed.startRow ? (
        <JsonReader
          feed={feed}
          initialPosition={target}
          visible={visible}
          onPositionChange={onPositionChange}
          onViewportReady={focusOnLoad || onViewportReady ? onReaderReady : undefined}
          onRangeChanged={onRangeChanged}
          pump={pump}
        />
      ) : null}
    </section>
  );
}

function JsonReader({
  feed,
  initialPosition,
  visible,
  onPositionChange,
  onViewportReady,
  onRangeChanged,
  pump,
}: JsonReaderProps) {
  const { virtuosoRef, scrollerRef, interrupt, onScroll, onScrollingChange, refresh } = useJsonPosition({
    initialPosition,
    startRow: feed.startRow,
    visible,
    onPositionChange,
    onViewportReady,
  });
  useLayoutEffect(() => {
    refresh();
  }, [feed, refresh]);
  const itemContent = useCallback(
    (index: number) => {
      const row = feed.startRow + index;
      const record = jsonRecordAt(feed, row);
      if (record) return <JsonRecordText record={record} last={feed.endOfResult && row === feed.nextRow - 1} />;
      const lineCount = feed.pageLineCounts[Math.floor(index / JSON_PAGE_SIZE)][index % JSON_PAGE_SIZE];
      return (
        <div
          className="viewer__json-line viewer__json-placeholder"
          data-json-row={row}
          style={{ minHeight: `${lineCount * 1.1375}rem` }}
        >
          <span className="viewer__json-line-number" aria-hidden="true">
            {jsonLineAt(feed, row)}
          </span>
          <code className="viewer__json-line-text">Loading object {row + 1}…</code>
        </div>
      );
    },
    [feed],
  );
  const itemKey = useCallback((index: number) => feed.startRow + index, [feed.startRow]);
  const rangeChanged = useCallback(
    (range: ListRange) =>
      onRangeChanged({ startIndex: feed.startRow + range.startIndex, endIndex: feed.startRow + range.endIndex }),
    [feed.startRow, onRangeChanged],
  );
  const context = useMemo<JsonDisplayContext>(
    () => ({ endOfResult: feed.endOfResult, nextLine: feed.nextLine }),
    [feed.endOfResult, feed.nextLine],
  );
  return (
    <Virtuoso<JsonFeedRecord, JsonDisplayContext>
      ref={virtuosoRef}
      scrollerRef={scrollerRef}
      className="viewer__json-scroll"
      totalCount={feed.nextRow - feed.startRow}
      context={context}
      components={JSON_COMPONENTS}
      computeItemKey={itemKey}
      itemContent={itemContent}
      rangeChanged={rangeChanged}
      itemsRendered={refresh}
      initialTopMostItemIndex={Math.max(0, (initialPosition?.row ?? feed.startRow) - feed.startRow)}
      endReached={pump}
      increaseViewportBy={{ bottom: 320, top: 64 }}
      onScroll={onScroll}
      isScrolling={onScrollingChange}
      onPointerDownCapture={interrupt}
      onTouchMoveCapture={interrupt}
      onWheelCapture={interrupt}
      onKeyDownCapture={interrupt}
      aria-label="JSON result"
      tabIndex={0}
    />
  );
}

export { JsonResultView };
