import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Virtuoso, type Components, type ListRange } from "react-virtuoso";
import { JsonDocumentFooter, JsonDocumentHeader, JsonRecordText, type JsonDisplayContext } from "./JsonRecordText";
import { INVALID_JSON_RECORD_MESSAGE, validateJsonRecords, type FetchJsonPage } from "./jsonResultApi";
import { appendJsonPage, EMPTY_JSON_FEED, JSON_PAGE_SIZE, type JsonFeed, type JsonFeedRecord } from "./jsonResultFeed";
import { EXPIRED_RESULT_MESSAGE, type GridState } from "./queryDatasource";

const PREFETCH_ROWS = 10;
const JSON_COMPONENTS: Components<JsonFeedRecord, JsonDisplayContext> = {
  Header: JsonDocumentHeader,
  Footer: JsonDocumentFooter,
};

type JsonResultViewProps = {
  resultId: string;
  gridState: GridState;
  visible: boolean;
  fetchJson: FetchJsonPage;
};

/** Read one continuous JSON result while loading more rows ahead of the viewport. */
export function JsonResultView({ resultId, gridState, visible, fetchJson }: JsonResultViewProps) {
  const [feed, setFeed] = useState<JsonFeed>(EMPTY_JSON_FEED);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const feedRef = useRef(feed);
  const loadingRef = useRef(false);
  const errorRef = useRef<string | null>(null);
  const requestRef = useRef<AbortController | null>(null);
  const resumeRequest = useRef(false);

  /** Share startup, prefetch, and retry through one in-flight request. */
  const loadNext = useCallback(() => {
    const current = feedRef.current;
    if (!visible || loadingRef.current || errorRef.current || current.endOfResult) return;
    const controller = new AbortController();
    requestRef.current = controller;
    loadingRef.current = true;
    setLoading(true);
    const startRow = current.records.length;
    const request = { result_id: resultId, start_row: startRow, end_row: startRow + JSON_PAGE_SIZE, ...gridState };
    void fetchJson(request, controller.signal)
      .then((page) => {
        if (controller.signal.aborted) return;
        validateJsonRecords(page.records);
        const next = appendJsonPage(feedRef.current, page);
        feedRef.current = next;
        setFeed(next);
        errorRef.current = null;
        setError(null);
      })
      .catch((reason: unknown) => {
        if (controller.signal.aborted) return;
        const message = reason instanceof Error ? reason.message : "Could not load JSON rows.";
        errorRef.current = message;
        setError(message);
      })
      .finally(() => {
        if (requestRef.current === controller) {
          requestRef.current = null;
          loadingRef.current = false;
          setLoading(false);
        }
      });
  }, [visible, resultId, gridState, fetchJson]);

  useEffect(() => {
    if (visible && (feedRef.current.records.length === 0 || resumeRequest.current)
      && !feedRef.current.endOfResult) {
      resumeRequest.current = false;
      loadNext();
    }
    return () => {
      const request = requestRef.current;
      if (!request) return;
      resumeRequest.current = true;
      requestRef.current = null;
      loadingRef.current = false;
      request.abort();
      setLoading(false);
    };
  }, [visible, loadNext]);

  const onRangeChanged = useCallback((range: ListRange) => {
    if (range.endIndex >= feedRef.current.records.length - PREFETCH_ROWS) loadNext();
  }, [loadNext]);

  const itemContent = useCallback((index: number, record: JsonFeedRecord) => (
    <JsonRecordText record={record} last={feed.endOfResult && index === feed.records.length - 1} />
  ), [feed.endOfResult, feed.records.length]);

  const itemKey = useCallback((_index: number, record: JsonFeedRecord) => record.row, []);
  const context = useMemo<JsonDisplayContext>(
    () => ({ endOfResult: feed.endOfResult, nextLine: feed.nextLine }),
    [feed.endOfResult, feed.nextLine],
  );

  function retry() {
    errorRef.current = null;
    setError(null);
    loadNext();
  }

  const rangeLabel = feed.records.length === 0
    ? feed.endOfResult ? "No objects" : "JSON result"
    : `${feed.records.length} ${feed.endOfResult ? "objects" : "objects loaded"}`;

  return (
    <section className="viewer__json" aria-label="SQL result as JSON">
      <div className="viewer__json-header">
        <span>{rangeLabel}</span>
        {loading && visible && <span role="status">Loading JSON…</span>}
      </div>
      {error && (
        <p className="viewer__error" role="alert">
          {error}
          {error !== EXPIRED_RESULT_MESSAGE && error !== INVALID_JSON_RECORD_MESSAGE && <button type="button" onClick={retry}>Retry</button>}
        </p>
      )}
      {feed.endOfResult && feed.records.length === 0 ? (
        <div className="viewer__json-empty">[]</div>
      ) : (
        <Virtuoso<JsonFeedRecord, JsonDisplayContext>
          className="viewer__json-scroll"
          style={{ flex: "1 1 0", minHeight: 0 }}
          data={feed.records}
          context={context}
          components={JSON_COMPONENTS}
          computeItemKey={itemKey}
          itemContent={itemContent}
          rangeChanged={onRangeChanged}
          endReached={loadNext}
          increaseViewportBy={{ bottom: 320, top: 64 }}
          aria-label="JSON result"
          tabIndex={0}
        />
      )}
    </section>
  );
}
