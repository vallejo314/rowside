/**
 * CodeMirror SQL editor with schema completion, `Ctrl+Enter` execution, and
 * microtask-coalesced draft updates that suppress `ExternalChange` parent echoes.
 */

import { insertNewlineKeepIndent } from "@codemirror/commands";
import { type SQLConfig } from "@codemirror/lang-sql";
import CodeMirror, { EditorView, ExternalChange, keymap, Prec } from "@uiw/react-codemirror";
import { Button } from "@mantine/core";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { fetchDemoSchema } from "../api/demoApi";
import { type ResultSchema } from "../api/types";
import { sqlConfigForSchema, sqlWithSchemaCompletion } from "./sqlCompletion";

type SqlEditorProps = {
  mode: "light" | "dark";
  sqlDraft: string;
  defaultSql: string;
  onSqlDraftChange: (sql: string) => void;
  onRun: (query: string) => Promise<void>;
  fetchSchema?: (signal?: AbortSignal) => Promise<ResultSchema>;
  focusOnMount?: boolean;
  disabled?: boolean;
  viewName?: string | null;
  sqlConfig?: SQLConfig;
  actions?: ReactNode;
};
type SchemaRequest = { fetch: NonNullable<SqlEditorProps["fetchSchema"]>; external: boolean };
type SchemaResponse = { request: SchemaRequest; config: SQLConfig | null };
type PendingDraft = { value: string; view: EditorView; change: (value: string) => void };
type DraftDelivery = { pending: PendingDraft | null };

const EDITOR_EXTENSIONS = [
  Prec.high(keymap.of([{ key: "Enter", run: _insertNewline, shift: _insertNewline }])),
  EditorView.lineWrapping,
  EditorView.contentAttributes.of({ "aria-label": "SQL query" }),
];
const EMPTY_SQL_CONFIG: SQLConfig = {};

/**
 * Render the SQL editor with `Reset`, `Run` (`Ctrl+Enter`), and schema-aware completion.
 *
 * Uses `sqlConfig` directly when provided; otherwise fetches schema via
 * `fetchSchema` (defaulting to `fetchDemoSchema`) with abort-on-change and a
 * `Retry Suggestions` control on failure. When `focusOnMount` is set, focuses
 * the section heading on mount.
 */
function SqlEditor({
  mode,
  sqlDraft,
  defaultSql,
  onSqlDraftChange,
  onRun,
  fetchSchema = _fetchDefaultSchema,
  focusOnMount = false,
  disabled = false,
  viewName = null,
  sqlConfig,
  actions,
}: SqlEditorProps) {
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [schemaRequest, setSchemaRequest] = useState<SchemaRequest>({
    fetch: fetchSchema,
    external: Boolean(sqlConfig),
  });
  const [schemaResponse, setSchemaResponse] = useState<SchemaResponse | null>(null);
  // A fresh request identity prevents reusing suggestions after switching away and back.
  if (schemaRequest.fetch !== fetchSchema || schemaRequest.external !== Boolean(sqlConfig)) {
    setSchemaRequest({ fetch: fetchSchema, external: Boolean(sqlConfig) });
  }
  const currentSchema = schemaResponse?.request === schemaRequest ? schemaResponse : null;
  const schemaError = !sqlConfig && currentSchema?.config === null;
  const completionConfig = sqlConfig ?? currentSchema?.config ?? EMPTY_SQL_CONFIG;
  const runningRef = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  /*
   * @uiw/react-codemirror 4.25.12 can replay stale parent echoes through onChange.
   * Each effect lifetime owns its deliveries, which retain the originating callback.
   * Coalesce local edits per task; discard them if an external value replaces the document.
   * Publish after CodeMirror updates, before later native input/Run, to align parent and view.
   * See SqlEditor.mobile.browser.test.tsx for idle and mid-typing rollback regressions.
   */
  const draftDelivery = useRef<DraftDelivery | null>(null);

  useEffect(() => {
    const delivery: DraftDelivery = { pending: null };
    draftDelivery.current = delivery;
    return () => {
      draftDelivery.current = null;
    };
  }, []);

  const changeSqlDraft = useCallback(
    (value: string, view: EditorView) => {
      const delivery = draftDelivery.current;
      if (!delivery) return;
      const queued = delivery.pending !== null;
      delivery.pending = { value, view, change: onSqlDraftChange };
      if (queued) return;
      // Publish after CodeMirror's update, before another native input event can arrive.
      queueMicrotask(() => {
        if (draftDelivery.current !== delivery) return;
        const pending = delivery.pending;
        delivery.pending = null;
        if (pending && pending.view.state.doc.toString() === pending.value)
          flushSync(() => pending.change(pending.value));
      });
    },
    [onSqlDraftChange],
  );

  useEffect(() => {
    if (focusOnMount) heading.current?.focus();
  }, [focusOnMount]);

  /** Share the button's loading and error handling with the editor shortcut. */
  const runQuery = useCallback(
    async (sqlText: string) => {
      if (disabled || runningRef.current || !sqlText.trim()) return;
      runningRef.current = true;
      setRunning(true);
      setRunError(null);
      try {
        await onRun(sqlText);
      } catch (error) {
        setRunError(error instanceof Error ? error.message : "Could not run SQL.");
      } finally {
        runningRef.current = false;
        setRunning(false);
      }
    },
    [onRun, disabled],
  );

  const extensions = useMemo(
    () => [
      sqlWithSchemaCompletion(completionConfig),
      // Parent value replacements carry ExternalChange and must not echo back to the caller.
      // eslint-disable-next-line react-hooks/refs -- CodeMirror invokes the listener after render.
      EditorView.updateListener.of((update) => {
        if (update.docChanged && !update.transactions.some((transaction) => transaction.annotation(ExternalChange)))
          changeSqlDraft(update.state.doc.toString(), update.view);
      }),
      Prec.high(
        // eslint-disable-next-line react-hooks/refs -- CodeMirror invokes run on Ctrl+Enter, after render.
        keymap.of([
          {
            key: "Ctrl-Enter",
            run: (view) => {
              void runQuery(view.state.doc.toString());
              return true;
            },
          },
        ]),
      ),
      ...EDITOR_EXTENSIONS,
    ],
    [completionConfig, runQuery, changeSqlDraft],
  );

  useEffect(() => {
    if (schemaRequest.external) return;
    const controller = new AbortController();
    void Promise.resolve()
      .then(async () => {
        if (controller.signal.aborted) return;
        const nextSchema = await schemaRequest.fetch(controller.signal);
        if (controller.signal.aborted) return;
        setSchemaResponse({ request: schemaRequest, config: sqlConfigForSchema(nextSchema) });
      })
      .catch(() => {
        if (!controller.signal.aborted) setSchemaResponse({ request: schemaRequest, config: null });
      });
    return () => controller.abort();
  }, [schemaRequest]);

  return (
    <section className="viewer__query" aria-labelledby="query-heading">
      <div className="viewer__query-header">
        <h2 id="query-heading" ref={heading} tabIndex={-1}>
          {viewName ? `Query · ${viewName}` : "Query"}
        </h2>
        <div className="viewer__query-actions">
          {actions}
          <Button
            type="button"
            size="xs"
            variant="light"
            disabled={running || disabled}
            onClick={() => {
              onSqlDraftChange(defaultSql);
              setRunError(null);
            }}
          >
            Reset
          </Button>
          <Button
            type="button"
            size="xs"
            disabled={running || disabled || !sqlDraft.trim()}
            title="Run SQL (Ctrl+Enter)"
            aria-keyshortcuts="Control+Enter"
            onClick={() => void runQuery(sqlDraft)}
          >
            {running ? "Running…" : "Run"}
          </Button>
        </div>
      </div>
      <CodeMirror value={sqlDraft} extensions={extensions} theme={mode} editable={!disabled} readOnly={disabled} />
      {(runError || schemaError) && (
        <p role={runError ? "alert" : undefined}>
          {runError}
          {schemaError && (
            <span role="status">
              {runError && " "}
              Column suggestions are unavailable.{" "}
              <Button
                type="button"
                size="xs"
                variant="subtle"
                onClick={() => {
                  setSchemaRequest((request) => ({ ...request }));
                }}
              >
                Retry Suggestions
              </Button>
            </span>
          )}
        </p>
      )}
    </section>
  );
}

function _fetchDefaultSchema(signal?: AbortSignal): Promise<ResultSchema> {
  return fetchDemoSchema({}, signal);
}

function _insertNewline(view: EditorView): boolean {
  return view.state.readOnly || insertNewlineKeepIndent(view);
}

export { SqlEditor };
