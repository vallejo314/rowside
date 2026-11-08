import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Button } from "@mantine/core";
import { Virtuoso, type Components, type ListRange } from "react-virtuoso";
import { JsonDocumentFooter, JsonDocumentHeader, JsonRecordText, type JsonDisplayContext } from "./JsonRecordText";
import { INVALID_JSON_PAGE_MESSAGE, INVALID_JSON_RECORD_MESSAGE, validateJsonRecords } from "./jsonValidation";
import { type FetchJsonPage } from "../api/contracts";
import {
  appendJsonPage,
  EMPTY_JSON_FEED,
  JSON_PAGE_SIZE,
  JSON_ROWS_CHANGED_MESSAGE,
  jsonLineAt,
  jsonRecordAt,
  nextJsonPageStart,
  restoreJsonPage,
  type JsonFeedRecord,
} from "./jsonResultFeed";
import { EXPIRED_RESULT_MESSAGE } from "../api/responses";
import { type ResultViewState } from "../api/contracts";

const PREFETCH_ROWS = 10;
const JSON_COMPONENTS: Components<JsonFeedRecord, JsonDisplayContext> = {
  Header: JsonDocumentHeader,
  Footer: JsonDocumentFooter,
};

type JsonResultViewProps = {
  resultId: string;
  gridState: ResultViewState;
  visible: boolean;
  fetchJson: FetchJsonPage;
};

/** Keep each result and grid state in its own JSON document. */
function JsonResultView(props: JsonResultViewProps) {
  return <JsonResultSession key={JSON.stringify([props.resultId, props.gridState])} {...props} />;
}

/** Read one continuous JSON result while loading more rows ahead of the viewport. */
function JsonResultSession({ resultId, gridState, visible, fetchJson }: JsonResultViewProps) {
  const [feed, setFeed] = useState(EMPTY_JSON_FEED);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const feedRef = useRef(feed);
  const loadingRef = useRef(false);
  const errorRef = useRef<string | null>(null);
  const requestRef = useRef<AbortController | null>(null);
  const rangeRef = useRef<ListRange>({ startIndex: 0, endIndex: 0 });
  const pumpRef = useRef<() => void>(() => {});

  /** Share forward loads and backward refetches through one in-flight request. */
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
          if (
            !page ||
            !Array.isArray(page.records) ||
            typeof page.end_of_result !== "boolean" ||
            !Number.isSafeInteger(page.start_row) ||
            page.start_row < 0
          )
            throw new Error(INVALID_JSON_PAGE_MESSAGE);
          if (page.start_row !== startRow || page.records.length > JSON_PAGE_SIZE)
            throw new Error(JSON_ROWS_CHANGED_MESSAGE);
          validateJsonRecords(page.records);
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
    [visible, resultId, gridState, fetchJson],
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

  const itemContent = useCallback(
    (index: number) => {
      const record = jsonRecordAt(feed, index);
      if (record) return <JsonRecordText record={record} last={feed.endOfResult && index === feed.nextRow - 1} />;
      const lineCount = feed.pageLineCounts[Math.floor(index / JSON_PAGE_SIZE)][index % JSON_PAGE_SIZE];
      // Estimate placeholder height from each record's physical line count until its text reloads.
      return (
        <div className="viewer__json-line viewer__json-placeholder" style={{ minHeight: `${lineCount * 1.1375}rem` }}>
          <span className="viewer__json-line-number" aria-hidden="true">
            {jsonLineAt(feed, index)}
          </span>
          <code className="viewer__json-line-text">Loading object {index + 1}…</code>
        </div>
      );
    },
    [feed],
  );

  const itemKey = useCallback((index: number) => index, []);
  const context = useMemo<JsonDisplayContext>(
    () => ({ endOfResult: feed.endOfResult, nextLine: feed.nextLine }),
    [feed.endOfResult, feed.nextLine],
  );

  function retry() {
    errorRef.current = null;
    setError(null);
    pump();
  }

  const rangeLabel =
    feed.nextRow === 0
      ? feed.endOfResult
        ? "No objects"
        : "JSON result"
      : `${feed.nextRow} ${feed.endOfResult ? "objects" : "objects loaded"}`;

  return (
    <section className="viewer__json" aria-label="SQL result as JSON">
      <div className="viewer__json-header">
        <span>{rangeLabel}</span>
        {loading && visible && <span role="status">Loading JSON…</span>}
      </div>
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
      {feed.endOfResult && feed.nextRow === 0 ? (
        <div className="viewer__json-empty">[]</div>
      ) : (
        <Virtuoso<JsonFeedRecord, JsonDisplayContext>
          className="viewer__json-scroll"
          totalCount={feed.nextRow}
          context={context}
          components={JSON_COMPONENTS}
          computeItemKey={itemKey}
          itemContent={itemContent}
          rangeChanged={onRangeChanged}
          endReached={pump}
          increaseViewportBy={{ bottom: 320, top: 64 }}
          aria-label="JSON result"
          tabIndex={0}
        />
      )}
    </section>
  );
}

export { JsonResultView };
